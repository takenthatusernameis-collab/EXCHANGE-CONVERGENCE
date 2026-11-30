"""Capture synchronized public BBO ticker streams from Bitget and MEXC.

The collector is read-only. It captures best bid/ask events for a selected subset
of the complete common universe. It does not submit orders or maintain full
multi-level depth books; depth remains a separate validation stage.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import json
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

try:
    from websockets.asyncio.client import connect
except ImportError as exc:  # pragma: no cover - package dependency guard
    raise RuntimeError(
        "WebSocket capture requires the 'websockets' package; install exchange-convergence[dev]"
    ) from exc

from .adapters import BitgetPublicAdapter, MexcPublicAdapter, PublicApiError
from .models import Exchange, as_decimal
from .universe import CommonContract, build_common_universe


BITGET_WS_URL = "wss://ws.bitget.com/v2/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge"


@dataclass(frozen=True, slots=True)
class LiveQuote:
    exchange: Exchange
    symbol: str
    bid: Decimal
    ask: Decimal
    last: Decimal | None
    exchange_timestamp_ms: int
    received_timestamp_ms: int

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("quote symbol is missing")
        if not self.bid.is_finite() or not self.ask.is_finite():
            raise ValueError("quote prices must be finite")
        if self.bid <= 0 or self.ask <= 0 or self.bid >= self.ask:
            raise ValueError("invalid or crossed best bid/ask")
        if self.exchange_timestamp_ms <= 0 or self.received_timestamp_ms <= 0:
            raise ValueError("quote timestamps must be positive")

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")


@dataclass(frozen=True, slots=True)
class ParsedFrame:
    quote: LiveQuote | None
    event_type: str
    symbol: str
    raw: dict[str, Any]


def _decode_message(message: str | bytes) -> str:
    if isinstance(message, str):
        return message
    if message[:2] == b"\x1f\x8b":
        return gzip.decompress(message).decode("utf-8")
    return message.decode("utf-8")


def parse_bitget_ticker_frame(
    message: str | bytes, received_timestamp_ms: int
) -> ParsedFrame:
    """Parse Bitget classic public ticker WebSocket messages."""
    text = _decode_message(message)
    if text == "pong":
        return ParsedFrame(None, "pong", "", {"raw": text})
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Bitget WebSocket frame must be a JSON object")

    event = str(payload.get("event", ""))
    arg = payload.get("arg") or {}
    symbol = str(arg.get("instId") or arg.get("symbol") or "")
    if event:
        return ParsedFrame(None, event, symbol, payload)

    channel = arg.get("channel") or arg.get("topic")
    if channel != "ticker":
        return ParsedFrame(None, "other", symbol, payload)

    rows = payload.get("data")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise ValueError(f"Bitget ticker frame for {symbol} omitted data")
    row = rows[0]
    if not symbol:
        symbol = str(row.get("symbol", ""))
    exchange_ts = row.get("ts") or payload.get("ts")
    if not symbol:
        symbol = str(row.get("instId") or row.get("symbol") or "")
    if not symbol or exchange_ts is None:
        raise ValueError("Bitget ticker frame omitted symbol or timestamp")

    bid_value = row.get("bidPr") if row.get("bidPr") is not None else row.get("bid1Price")
    ask_value = row.get("askPr") if row.get("askPr") is not None else row.get("ask1Price")
    last_value = row.get("lastPr") if row.get("lastPr") is not None else row.get("lastPrice")
    quote = LiveQuote(
        exchange=Exchange.BITGET,
        symbol=symbol,
        bid=as_decimal(bid_value, field_name="bidPr/bid1Price"),
        ask=as_decimal(ask_value, field_name="askPr/ask1Price"),
        last=(
            as_decimal(last_value, field_name="lastPr/lastPrice")
            if last_value not in (None, "")
            else None
        ),
        exchange_timestamp_ms=int(exchange_ts),
        received_timestamp_ms=received_timestamp_ms,
    )
    return ParsedFrame(quote, str(payload.get("action", "ticker")), symbol, payload)


def parse_mexc_ticker_frame(
    message: str | bytes, received_timestamp_ms: int
) -> ParsedFrame:
    """Parse MEXC public per-symbol push.ticker WebSocket messages."""
    text = _decode_message(message)
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("MEXC WebSocket frame must be a JSON object")

    channel = str(payload.get("channel", ""))
    symbol = str(payload.get("symbol", ""))
    if channel != "push.ticker":
        return ParsedFrame(None, channel or "other", symbol, payload)

    row = payload.get("data")
    if not isinstance(row, dict):
        raise ValueError(f"MEXC ticker frame for {symbol} omitted data")
    if not symbol:
        symbol = str(row.get("symbol", ""))
    exchange_ts = row.get("timestamp") or payload.get("ts")
    if not symbol or exchange_ts is None:
        raise ValueError("MEXC ticker frame omitted symbol or timestamp")

    quote = LiveQuote(
        exchange=Exchange.MEXC,
        symbol=symbol,
        bid=as_decimal(row.get("bid1"), field_name="bid1"),
        ask=as_decimal(row.get("ask1"), field_name="ask1"),
        last=(
            as_decimal(row["lastPrice"], field_name="lastPrice")
            if row.get("lastPrice") not in (None, "")
            else None
        ),
        exchange_timestamp_ms=int(exchange_ts),
        received_timestamp_ms=received_timestamp_ms,
    )
    return ParsedFrame(quote, channel, symbol, payload)


class JsonlWriter:
    """Append-only JSONL output; flush at bounded intervals and on close."""

    def __init__(self, path: Path, *, flush_every: int = 50) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a", encoding="utf-8")
        self.flush_every = flush_every
        self.pending = 0

    def write(self, row: dict[str, Any]) -> None:
        self.handle.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
        self.pending += 1
        if self.pending >= self.flush_every:
            self.handle.flush()
            self.pending = 0

    def close(self) -> None:
        self.handle.flush()
        self.handle.close()


class MexcSubscriptionRateGate:
    """Conservative global pacing for MEXC per-symbol subscription messages."""

    def __init__(self, interval_seconds: float = 0.11) -> None:
        self.interval_seconds = interval_seconds
        self.last_sent = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = asyncio.get_running_loop().time()
            delay = self.interval_seconds - (now - self.last_sent)
            if delay > 0:
                await asyncio.sleep(delay)
            self.last_sent = asyncio.get_running_loop().time()


class CaptureState:
    def __init__(
        self,
        *,
        pairs: tuple[CommonContract, ...],
        raw_writer: JsonlWriter,
        pair_writer: JsonlWriter,
        max_source_skew_ms: int,
        max_receive_skew_ms: int,
    ) -> None:
        self.pairs = pairs
        self.raw_writer = raw_writer
        self.pair_writer = pair_writer
        self.max_source_skew_ms = max_source_skew_ms
        self.max_receive_skew_ms = max_receive_skew_ms
        self.latest: dict[tuple[Exchange, str], LiveQuote] = {}
        self.bitget_to_pair = {p.bitget.symbol: p for p in pairs}
        self.mexc_to_pair = {p.mexc.symbol: p for p in pairs}
        self.stats: Counter[str] = Counter()
        self.errors: list[dict[str, Any]] = []
        self.source_skew_samples: list[int] = []
        self.receive_skew_samples: list[int] = []
        self.max_metric_samples = 100_000

    def record_message(
        self,
        *,
        exchange: Exchange,
        connection_id: str,
        received_timestamp_ms: int,
        raw_message: str | bytes,
        frame: ParsedFrame | None = None,
        parse_error: str | None = None,
    ) -> None:
        if isinstance(raw_message, bytes):
            raw_text = raw_message.decode("utf-8", errors="replace")
        else:
            raw_text = raw_message
        self.raw_writer.write(
            {
                "exchange": exchange.value,
                "connection_id": connection_id,
                "received_timestamp_ms": received_timestamp_ms,
                "event_type": frame.event_type if frame else "parse_error",
                "symbol": frame.symbol if frame else "",
                "parse_error": parse_error,
                "raw_message": raw_text,
            }
        )
        self.stats[f"{exchange.value}_frames_received"] += 1
        if parse_error:
            self.stats[f"{exchange.value}_parse_errors"] += 1
            if len(self.errors) < 500:
                self.errors.append(
                    {
                        "exchange": exchange.value,
                        "connection_id": connection_id,
                        "received_timestamp_ms": received_timestamp_ms,
                        "error": parse_error,
                        "raw_message": raw_text[:1000],
                    }
                )
        elif frame and frame.event_type in ("subscribe", "rs.sub.ticker"):
            self.stats[f"{exchange.value}_subscription_acks"] += 1
        elif frame and frame.event_type in ("error", "rs.error"):
            self.stats[f"{exchange.value}_subscription_errors"] += 1
            if len(self.errors) < 500:
                self.errors.append(
                    {
                        "exchange": exchange.value,
                        "connection_id": connection_id,
                        "received_timestamp_ms": received_timestamp_ms,
                        "error": str(frame.raw),
                    }
                )

    def record_quote(
        self,
        *,
        quote: LiveQuote,
        connection_id: str,
        raw_payload: dict[str, Any],
    ) -> None:
        self.latest[(quote.exchange, quote.symbol)] = quote
        self.stats[f"{quote.exchange.value}_ticker_updates"] += 1

        pair = (
            self.bitget_to_pair.get(quote.symbol)
            if quote.exchange is Exchange.BITGET
            else self.mexc_to_pair.get(quote.symbol)
        )
        if pair is None:
            self.stats["unmatched_stream_symbols"] += 1
            return

        bitget_quote = self.latest.get((Exchange.BITGET, pair.bitget.symbol))
        mexc_quote = self.latest.get((Exchange.MEXC, pair.mexc.symbol))
        if bitget_quote is None or mexc_quote is None:
            return

        source_skew = abs(
            bitget_quote.exchange_timestamp_ms - mexc_quote.exchange_timestamp_ms
        )
        receive_skew = abs(
            bitget_quote.received_timestamp_ms - mexc_quote.received_timestamp_ms
        )
        self._append_metric(self.source_skew_samples, source_skew)
        self._append_metric(self.receive_skew_samples, receive_skew)

        spread = Decimal("100") * (bitget_quote.mid / mexc_quote.mid).ln()
        if spread > 0:
            richer = "bitget"
            executable_edge = Decimal("100") * (
                bitget_quote.bid / mexc_quote.ask - Decimal("1")
            )
        elif spread < 0:
            richer = "mexc"
            executable_edge = Decimal("100") * (
                mexc_quote.bid / bitget_quote.ask - Decimal("1")
            )
        else:
            richer = "equal"
            executable_edge = Decimal("0")

        quality_reasons: list[str] = []
        if source_skew > self.max_source_skew_ms:
            quality_reasons.append("exchange_timestamp_skew")
        if receive_skew > self.max_receive_skew_ms:
            quality_reasons.append("local_receive_time_skew")
        quality = not quality_reasons
        self.stats["paired_observations"] += 1
        if quality:
            self.stats["paired_observations_quality_pass"] += 1
        else:
            self.stats["paired_observations_quality_fail"] += 1

        observation = {
            "observed_at_local_ms": quote.received_timestamp_ms,
            "base_asset": pair.base_asset,
            "bitget_symbol": pair.bitget.symbol,
            "mexc_symbol": pair.mexc.symbol,
            "trigger_exchange": quote.exchange.value,
            "bitget_exchange_timestamp_ms": bitget_quote.exchange_timestamp_ms,
            "mexc_exchange_timestamp_ms": mexc_quote.exchange_timestamp_ms,
            "bitget_received_timestamp_ms": bitget_quote.received_timestamp_ms,
            "mexc_received_timestamp_ms": mexc_quote.received_timestamp_ms,
            "exchange_timestamp_skew_ms": source_skew,
            "local_receive_time_skew_ms": receive_skew,
            "bitget_bid": str(bitget_quote.bid),
            "bitget_ask": str(bitget_quote.ask),
            "mexc_bid": str(mexc_quote.bid),
            "mexc_ask": str(mexc_quote.ask),
            "signed_log_mid_spread_pct": str(spread),
            "richer_venue": richer,
            "gross_executable_entry_edge_pct": str(executable_edge),
            "data_quality_pass": quality,
            "data_quality_reasons": quality_reasons,
            "trigger_payload": raw_payload,
        }
        self.pair_writer.write(observation)

    def _append_metric(self, target: list[int], value: int) -> None:
        if len(target) < self.max_metric_samples:
            target.append(value)

    def summary(self) -> dict[str, Any]:
        return {
            "stats": dict(self.stats),
            "paired_observation_source_skew_ms_median": (
                statistics.median(self.source_skew_samples)
                if self.source_skew_samples
                else None
            ),
            "paired_observation_receive_skew_ms_median": (
                statistics.median(self.receive_skew_samples)
                if self.receive_skew_samples
                else None
            ),
            "source_skew_sample_count": len(self.source_skew_samples),
            "receive_skew_sample_count": len(self.receive_skew_samples),
            "errors_sample": self.errors,
        }


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[index:index + size] for index in range(0, len(items), size)]


async def _run_bitget_batch(
    symbols: list[str],
    *,
    state: CaptureState,
    deadline: float,
    connection_number: int,
) -> None:
    loop = asyncio.get_running_loop()
    connection_id = f"bitget-{connection_number}"
    backoff = 1.0

    while loop.time() < deadline:
        try:
            async with connect(
                BITGET_WS_URL,
                open_timeout=15,
                close_timeout=3,
                ping_interval=None,
                max_size=2**22,
                compression=None,
            ) as websocket:
                state.stats["bitget_connections_opened"] += 1
                args = [
                    {
                        "instType": "USDT-FUTURES",
                        "channel": "ticker",
                        "instId": symbol,
                    }
                    for symbol in symbols
                ]
                await websocket.send(
                    json.dumps({"op": "subscribe", "args": args}, separators=(",", ":"))
                )
                state.stats["bitget_symbols_requested"] += len(symbols)
                next_ping = loop.time() + 30.0
                backoff = 1.0

                while loop.time() < deadline:
                    timeout = min(1.0, max(0.05, next_ping - loop.time()), deadline - loop.time())
                    try:
                        message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
                    except TimeoutError:
                        if loop.time() >= next_ping:
                            await websocket.send("ping")
                            state.stats["bitget_heartbeat_pings"] += 1
                            next_ping = loop.time() + 30.0
                        continue

                    received = time.time_ns() // 1_000_000
                    try:
                        frame = parse_bitget_ticker_frame(message, received)
                    except Exception as exc:
                        state.record_message(
                            exchange=Exchange.BITGET,
                            connection_id=connection_id,
                            received_timestamp_ms=received,
                            raw_message=message,
                            parse_error=f"{type(exc).__name__}: {exc}",
                        )
                        continue

                    state.record_message(
                        exchange=Exchange.BITGET,
                        connection_id=connection_id,
                        received_timestamp_ms=received,
                        raw_message=message,
                        frame=frame,
                    )
                    if frame.quote is not None:
                        state.record_quote(
                            quote=frame.quote,
                            connection_id=connection_id,
                            raw_payload=frame.raw,
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["bitget_connection_errors"] += 1
            if len(state.errors) < 500:
                state.errors.append(
                    {
                        "exchange": "bitget",
                        "connection_id": connection_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            await asyncio.sleep(min(backoff, max(0.0, deadline - loop.time())))
            backoff = min(backoff * 2, 15.0)


async def _run_mexc_batch(
    symbols: list[str],
    *,
    state: CaptureState,
    deadline: float,
    connection_number: int,
    rate_gate: MexcSubscriptionRateGate,
) -> None:
    loop = asyncio.get_running_loop()
    connection_id = f"mexc-{connection_number}"
    backoff = 1.0

    while loop.time() < deadline:
        try:
            async with connect(
                MEXC_WS_URL,
                open_timeout=15,
                close_timeout=3,
                ping_interval=None,
                max_size=2**22,
                compression=None,
            ) as websocket:
                state.stats["mexc_connections_opened"] += 1
                for symbol in symbols:
                    await rate_gate.wait()
                    await websocket.send(
                        json.dumps(
                            {"method": "sub.ticker", "param": {"symbol": symbol}},
                            separators=(",", ":"),
                        )
                    )
                    state.stats["mexc_symbols_requested"] += 1
                    if loop.time() >= deadline:
                        break

                next_ping = loop.time() + 15.0
                backoff = 1.0

                while loop.time() < deadline:
                    timeout = min(1.0, max(0.05, next_ping - loop.time()), deadline - loop.time())
                    try:
                        message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
                    except TimeoutError:
                        if loop.time() >= next_ping:
                            await websocket.send('{"method":"ping"}')
                            state.stats["mexc_heartbeat_pings"] += 1
                            next_ping = loop.time() + 15.0
                        continue

                    received = time.time_ns() // 1_000_000
                    try:
                        frame = parse_mexc_ticker_frame(message, received)
                    except Exception as exc:
                        state.record_message(
                            exchange=Exchange.MEXC,
                            connection_id=connection_id,
                            received_timestamp_ms=received,
                            raw_message=message,
                            parse_error=f"{type(exc).__name__}: {exc}",
                        )
                        continue

                    state.record_message(
                        exchange=Exchange.MEXC,
                        connection_id=connection_id,
                        received_timestamp_ms=received,
                        raw_message=message,
                        frame=frame,
                    )
                    if frame.quote is not None:
                        state.record_quote(
                            quote=frame.quote,
                            connection_id=connection_id,
                            raw_payload=frame.raw,
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["mexc_connection_errors"] += 1
            if len(state.errors) < 500:
                state.errors.append(
                    {
                        "exchange": "mexc",
                        "connection_id": connection_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            await asyncio.sleep(min(backoff, max(0.0, deadline - loop.time())))
            backoff = min(backoff * 2, 15.0)


def _write_universe_selection(
    path: Path,
    *,
    pairs: tuple[CommonContract, ...],
    selected_symbols: set[str],
    bitget_turnover: dict[str, Decimal],
    mexc_turnover: dict[str, Decimal],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "base_asset",
            "bitget_symbol",
            "mexc_symbol",
            "bitget_status",
            "mexc_status",
            "bitget_turnover_24h_usdt",
            "mexc_turnover_24h_usdt",
            "weaker_venue_turnover_24h_usdt",
            "selected_for_stream_capture",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for pair in pairs:
            b_turnover = bitget_turnover.get(pair.bitget.symbol)
            m_turnover = mexc_turnover.get(pair.mexc.symbol)
            weaker = (
                min(b_turnover, m_turnover)
                if b_turnover is not None and m_turnover is not None
                else None
            )
            writer.writerow(
                {
                    "base_asset": pair.base_asset,
                    "bitget_symbol": pair.bitget.symbol,
                    "mexc_symbol": pair.mexc.symbol,
                    "bitget_status": pair.bitget.status,
                    "mexc_status": pair.mexc.status,
                    "bitget_turnover_24h_usdt": (
                        str(b_turnover) if b_turnover is not None else ""
                    ),
                    "mexc_turnover_24h_usdt": (
                        str(m_turnover) if m_turnover is not None else ""
                    ),
                    "weaker_venue_turnover_24h_usdt": (
                        str(weaker) if weaker is not None else ""
                    ),
                    "selected_for_stream_capture": (
                        pair.base_asset in selected_symbols
                    ),
                }
            )


async def run_capture(
    *,
    output_dir: Path,
    duration_seconds: int = 300,
    max_symbols: int = 50,
    batch_size: int = 40,
    max_source_skew_ms: int = 1_500,
    max_receive_skew_ms: int = 1_500,
) -> dict[str, Any]:
    if duration_seconds < 10:
        raise ValueError("duration_seconds must be at least 10")
    if max_symbols < 0:
        raise ValueError("max_symbols must be zero (all) or a positive integer")
    if batch_size < 1 or batch_size > 50:
        raise ValueError("batch_size must be between 1 and 50")
    if min(max_source_skew_ms, max_receive_skew_ms) < 0:
        raise ValueError("timestamp tolerances must be non-negative")

    output_dir.mkdir(parents=True, exist_ok=True)
    started_at = time.time_ns() // 1_000_000

    bitget = BitgetPublicAdapter()
    mexc = MexcPublicAdapter()
    bitget_contracts = bitget.contracts()
    mexc_contracts = mexc.contracts()
    bitget_tickers = bitget.tickers()
    mexc_tickers = mexc.tickers()
    universe = build_common_universe(bitget_contracts, mexc_contracts)

    bitget_turnover = {
        symbol: ticker.turnover_24h_usdt for symbol, ticker in bitget_tickers.items()
    }
    mexc_turnover = {
        symbol: ticker.turnover_24h_usdt for symbol, ticker in mexc_tickers.items()
    }

    ranked: list[tuple[Decimal, CommonContract]] = []
    unranked: list[CommonContract] = []
    for pair in universe.common:
        b_turnover = bitget_turnover.get(pair.bitget.symbol)
        m_turnover = mexc_turnover.get(pair.mexc.symbol)
        if b_turnover is None or m_turnover is None:
            unranked.append(pair)
        else:
            ranked.append((min(b_turnover, m_turnover), pair))
    ranked.sort(key=lambda item: item[0], reverse=True)
    ordered_pairs = [pair for _, pair in ranked] + unranked
    if max_symbols == 0:
        selected_pairs = tuple(ordered_pairs)
    else:
        selected_pairs = tuple(ordered_pairs[:max_symbols])
    selected_base_symbols = {pair.base_asset for pair in selected_pairs}

    _write_universe_selection(
        output_dir / "stream_universe.csv",
        pairs=universe.common,
        selected_symbols=selected_base_symbols,
        bitget_turnover=bitget_turnover,
        mexc_turnover=mexc_turnover,
    )

    raw_writer = JsonlWriter(output_dir / "raw_ticker_events.jsonl")
    pair_writer = JsonlWriter(output_dir / "paired_ticker_observations.jsonl")
    state = CaptureState(
        pairs=selected_pairs,
        raw_writer=raw_writer,
        pair_writer=pair_writer,
        max_source_skew_ms=max_source_skew_ms,
        max_receive_skew_ms=max_receive_skew_ms,
    )

    bitget_symbols = [pair.bitget.symbol for pair in selected_pairs]
    mexc_symbols = [pair.mexc.symbol for pair in selected_pairs]
    bitget_batches = _chunks(bitget_symbols, batch_size)
    # MEXC does not document a channel-subscription maximum per connection.
    # Use the same conservative batch size and globally pace subscribe messages.
    mexc_batches = _chunks(mexc_symbols, batch_size)
    deadline = asyncio.get_running_loop().time() + duration_seconds
    rate_gate = MexcSubscriptionRateGate(interval_seconds=0.11)

    tasks = [
        asyncio.create_task(
            _run_bitget_batch(
                batch,
                state=state,
                deadline=deadline,
                connection_number=index,
            )
        )
        for index, batch in enumerate(bitget_batches, start=1)
    ]
    tasks.extend(
        asyncio.create_task(
            _run_mexc_batch(
                batch,
                state=state,
                deadline=deadline,
                connection_number=index,
                rate_gate=rate_gate,
            )
        )
        for index, batch in enumerate(mexc_batches, start=1)
    )
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raw_writer.close()
        pair_writer.close()

    completed_at = time.time_ns() // 1_000_000
    summary = {
        "started_at_utc_ms": started_at,
        "completed_at_utc_ms": completed_at,
        "elapsed_seconds": round((completed_at - started_at) / 1000, 3),
        "data_scope": "public BBO ticker streams; no depth book reconstruction",
        "complete_common_universe_count": len(universe.common),
        "selected_stream_symbol_count": len(selected_pairs),
        "unranked_common_count": len(unranked),
        "unselected_common_count": len(universe.common) - len(selected_pairs),
        "max_symbols_option": max_symbols,
        "batch_size": batch_size,
        "bitget_connection_batch_count": len(bitget_batches),
        "mexc_connection_batch_count": len(mexc_batches),
        "max_source_skew_ms": max_source_skew_ms,
        "max_receive_skew_ms": max_receive_skew_ms,
        **state.summary(),
        "important": (
            "This is forward best-bid/ask collection only. It does not reconstruct "
            "multi-level depth, validate execution size, or simulate orders. "
            "Contracts outside selected_stream_symbol_count remain in stream_universe.csv "
            "but were not subscribed in this run."
        ),
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("capture-output"))
    parser.add_argument("--duration-seconds", type=int, default=300)
    parser.add_argument(
        "--max-symbols",
        type=int,
        default=50,
        help="0 subscribes all common contracts; positive values select by weaker-venue turnover",
    )
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--max-source-skew-ms", type=int, default=1_500)
    parser.add_argument("--max-receive-skew-ms", type=int, default=1_500)
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(
            run_capture(
                output_dir=args.output_dir,
                duration_seconds=args.duration_seconds,
                max_symbols=args.max_symbols,
                batch_size=args.batch_size,
                max_source_skew_ms=args.max_source_skew_ms,
                max_receive_skew_ms=args.max_receive_skew_ms,
            )
        )
    except (PublicApiError, ValueError, OSError, TimeoutError) as exc:
        print(f"CAPTURE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
