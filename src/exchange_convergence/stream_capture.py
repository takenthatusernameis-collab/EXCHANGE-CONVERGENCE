"""Capture synchronized public BBO ticker streams from Bitget and MEXC.

The collector is read-only. It captures best bid/ask events for a selected subset
of the complete common universe. It does not submit orders or maintain full
multi-level depth books; depth remains a separate validation stage.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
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
from .depth_protocols import parse_mexc_protobuf_wrapper
from .models import Exchange, as_decimal
from .universe import CommonContract, build_common_universe


BITGET_WS_URL = "wss://ws.bitget.com/v2/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge?Trans-Protocol=Protobuf"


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
class ClockCalibration:
    """Map venue event timestamps into the collector's local UTC clock domain.

    offset_ms = local_clock - venue_clock, estimated from the midpoint of a
    public server-time request. The lowest-RTT probe is retained to minimize
    uncertainty from network round-trip delay.
    """

    exchange: Exchange
    server_time_ms: int
    local_before_ms: int
    local_after_ms: int

    def __post_init__(self) -> None:
        if self.server_time_ms <= 0 or self.local_before_ms <= 0:
            raise ValueError("clock calibration timestamps must be positive")
        if self.local_after_ms < self.local_before_ms:
            raise ValueError("clock calibration local times are reversed")

    @property
    def round_trip_ms(self) -> int:
        return self.local_after_ms - self.local_before_ms

    @property
    def offset_ms(self) -> int:
        local_midpoint = (self.local_before_ms + self.local_after_ms) // 2
        return local_midpoint - self.server_time_ms

    @property
    def uncertainty_ms(self) -> int:
        return (self.round_trip_ms + 1) // 2

    def to_local_time_ms(self, venue_timestamp_ms: int) -> int:
        return venue_timestamp_ms + self.offset_ms


def measure_clock_calibration(
    adapter: Any,
    exchange: Exchange,
    *,
    sample_count: int = 5,
) -> ClockCalibration:
    """Probe the exchange public server-time endpoint and keep the lowest RTT."""
    if sample_count < 1:
        raise ValueError("sample_count must be at least one")
    measurements: list[ClockCalibration] = []
    for _ in range(sample_count):
        local_before = time.time_ns() // 1_000_000
        server_time = adapter.server_time_ms()
        local_after = time.time_ns() // 1_000_000
        measurements.append(
            ClockCalibration(
                exchange=exchange,
                server_time_ms=server_time,
                local_before_ms=local_before,
                local_after_ms=local_after,
            )
        )
    return min(measurements, key=lambda item: item.round_trip_ms)


@dataclass(frozen=True, slots=True)
class ParsedFrame:
    quote: LiveQuote | None
    event_type: str
    symbol: str
    raw: dict[str, Any]
    quotes: tuple[LiveQuote, ...] = ()
    row_errors: tuple[dict[str, str], ...] = ()


def parse_mexc_tickers_frame(
    message: str | bytes, received_timestamp_ms: int
) -> ParsedFrame:
    """Parse MEXC's aggregate push.tickers stream for all perpetuals.

    The official channel broadcasts all contract tickers once per second. Its
    per-message ts is used when individual rows omit their own timestamp.
    Malformed rows are quarantined independently so one contract cannot discard
    the rest of the aggregate payload.
    """
    text = _decode_message(message)
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("MEXC aggregate ticker frame must be a JSON object")

    channel = str(payload.get("channel", ""))
    if channel != "push.tickers":
        return ParsedFrame(None, channel or "other", "", payload)

    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("MEXC push.tickers frame omitted data array")
    default_timestamp = payload.get("ts")
    quotes: list[LiveQuote] = []
    issues: list[dict[str, str]] = []
    for row in rows:
        symbol = str(row.get("symbol", "")) if isinstance(row, dict) else ""
        try:
            if not isinstance(row, dict):
                raise ValueError("ticker row must be an object")
            if not symbol:
                raise ValueError("ticker row omitted symbol")
            timestamp = row.get("timestamp") or default_timestamp
            if timestamp is None:
                raise ValueError("ticker row and frame omitted timestamp")
            quotes.append(
                LiveQuote(
                    exchange=Exchange.MEXC,
                    symbol=symbol,
                    bid=as_decimal(row.get("bid1"), field_name="bid1"),
                    ask=as_decimal(row.get("ask1"), field_name="ask1"),
                    last=(
                        as_decimal(row["lastPrice"], field_name="lastPrice")
                        if row.get("lastPrice") not in (None, "")
                        else None
                    ),
                    exchange_timestamp_ms=int(timestamp),
                    received_timestamp_ms=received_timestamp_ms,
                )
            )
        except (ValueError, TypeError) as exc:
            issues.append(
                {
                    "symbol": symbol or "<missing>",
                    "error": f"{type(exc).__name__}: {exc}",
                    "available_fields": (
                        ",".join(sorted(row)) if isinstance(row, dict) else ""
                    ),
                }
            )
    return ParsedFrame(
        None,
        channel,
        "",
        payload,
        quotes=tuple(quotes),
        row_errors=tuple(issues),
    )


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
    if isinstance(message, bytes) and not message.lstrip().startswith(b"{"):
        payload = parse_mexc_protobuf_wrapper(message)
        if payload.get("_protobuf_data_field") != 2017:
            raise ValueError("MEXC Protobuf ticker frame omitted TickerDetail")
    else:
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
        max_quote_age_ms: int,
        observation_interval_ms: int,
        bitget_clock: ClockCalibration,
        mexc_clock: ClockCalibration,
    ) -> None:
        self.pairs = pairs
        self.raw_writer = raw_writer
        self.pair_writer = pair_writer
        self.max_source_skew_ms = max_source_skew_ms
        self.max_receive_skew_ms = max_receive_skew_ms
        self.max_quote_age_ms = max_quote_age_ms
        self.observation_interval_ms = observation_interval_ms
        self.last_pair_emitted_ms: dict[str, int] = {}
        self.clock_calibrations = {
            Exchange.BITGET: bitget_clock,
            Exchange.MEXC: mexc_clock,
        }
        self.latest: dict[tuple[Exchange, str], LiveQuote] = {}
        self.per_symbol_quote_stats: dict[str, dict[str, int]] = {}
        self.bitget_to_pair = {p.bitget.symbol: p for p in pairs}
        self.mexc_to_pair = {p.mexc.symbol: p for p in pairs}
        self.stats: Counter[str] = Counter()
        self.errors: list[dict[str, Any]] = []
        self.source_skew_samples: list[int] = []
        self.raw_source_skew_samples: list[int] = []
        self.receive_skew_samples: list[int] = []
        self.bitget_quote_age_samples: list[int] = []
        self.mexc_quote_age_samples: list[int] = []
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
        raw_fields = (
            {"raw_message_base64": base64.b64encode(raw_message).decode("ascii")}
            if isinstance(raw_message, bytes)
            else {"raw_message": raw_message}
        )
        self.raw_writer.write(
            {
                "exchange": exchange.value,
                "connection_id": connection_id,
                "received_timestamp_ms": received_timestamp_ms,
                "event_type": frame.event_type if frame else "parse_error",
                "symbol": frame.symbol if frame else "",
                "parse_error": parse_error,
                **raw_fields,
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
                        **(
                            {"raw_message_base64": base64.b64encode(raw_message[:1024]).decode("ascii")}
                            if isinstance(raw_message, bytes)
                            else {"raw_message": raw_message[:1000]}
                        ),
                    }
                )
        elif frame and frame.event_type in ("subscribe", "rs.sub.ticker", "rs.sub.tickers"):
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
        if frame and frame.row_errors:
            self.stats[f"{exchange.value}_ticker_rows_quarantined"] += len(frame.row_errors)
            for row_error in frame.row_errors:
                if len(self.errors) >= 500:
                    break
                self.errors.append(
                    {
                        "exchange": exchange.value,
                        "connection_id": connection_id,
                        "received_timestamp_ms": received_timestamp_ms,
                        **row_error,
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
        per_symbol = self.per_symbol_quote_stats.setdefault(
            pair.base_asset,
            {"bitget_ticker_updates": 0, "mexc_ticker_updates": 0},
        )
        per_symbol[f"{quote.exchange.value}_ticker_updates"] += 1

        bitget_quote = self.latest.get((Exchange.BITGET, pair.bitget.symbol))
        mexc_quote = self.latest.get((Exchange.MEXC, pair.mexc.symbol))
        if bitget_quote is None or mexc_quote is None:
            return
        previous_emit = self.last_pair_emitted_ms.get(pair.base_asset, 0)
        if (
            previous_emit
            and quote.received_timestamp_ms - previous_emit < self.observation_interval_ms
        ):
            return
        self.last_pair_emitted_ms[pair.base_asset] = quote.received_timestamp_ms

        bitget_clock = self.clock_calibrations[Exchange.BITGET]
        mexc_clock = self.clock_calibrations[Exchange.MEXC]
        bitget_event_local_ms = bitget_clock.to_local_time_ms(
            bitget_quote.exchange_timestamp_ms
        )
        mexc_event_local_ms = mexc_clock.to_local_time_ms(
            mexc_quote.exchange_timestamp_ms
        )
        raw_source_skew = abs(
            bitget_quote.exchange_timestamp_ms - mexc_quote.exchange_timestamp_ms
        )
        source_skew = abs(bitget_event_local_ms - mexc_event_local_ms)
        receive_skew = abs(
            bitget_quote.received_timestamp_ms - mexc_quote.received_timestamp_ms
        )
        bitget_quote_age = bitget_quote.received_timestamp_ms - bitget_event_local_ms
        mexc_quote_age = mexc_quote.received_timestamp_ms - mexc_event_local_ms
        self._append_metric(self.raw_source_skew_samples, raw_source_skew)
        self._append_metric(self.source_skew_samples, source_skew)
        self._append_metric(self.receive_skew_samples, receive_skew)
        self._append_metric(self.bitget_quote_age_samples, bitget_quote_age)
        self._append_metric(self.mexc_quote_age_samples, mexc_quote_age)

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
            quality_reasons.append("clock_corrected_exchange_timestamp_skew")
        if receive_skew > self.max_receive_skew_ms:
            quality_reasons.append("local_receive_time_skew")
        if (
            bitget_quote_age > self.max_quote_age_ms
            or bitget_quote_age < -bitget_clock.uncertainty_ms
        ):
            quality_reasons.append("bitget_quote_age_out_of_range")
        if (
            mexc_quote_age > self.max_quote_age_ms
            or mexc_quote_age < -mexc_clock.uncertainty_ms
        ):
            quality_reasons.append("mexc_quote_age_out_of_range")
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
            "raw_exchange_timestamp_skew_ms": raw_source_skew,
            "clock_corrected_exchange_timestamp_skew_ms": source_skew,
            "local_receive_time_skew_ms": receive_skew,
            "bitget_clock_offset_ms": bitget_clock.offset_ms,
            "mexc_clock_offset_ms": mexc_clock.offset_ms,
            "bitget_clock_rtt_ms": bitget_clock.round_trip_ms,
            "mexc_clock_rtt_ms": mexc_clock.round_trip_ms,
            "bitget_corrected_event_local_ms": bitget_event_local_ms,
            "mexc_corrected_event_local_ms": mexc_event_local_ms,
            "bitget_quote_age_ms": bitget_quote_age,
            "mexc_quote_age_ms": mexc_quote_age,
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
        def median(values: list[int]) -> float | int | None:
            return statistics.median(values) if values else None

        return {
            "stats": dict(self.stats),
            "clock_calibrations": {
                exchange.value: {
                    "server_time_ms": calibration.server_time_ms,
                    "local_before_ms": calibration.local_before_ms,
                    "local_after_ms": calibration.local_after_ms,
                    "local_minus_server_offset_ms": calibration.offset_ms,
                    "round_trip_ms": calibration.round_trip_ms,
                    "uncertainty_ms": calibration.uncertainty_ms,
                }
                for exchange, calibration in self.clock_calibrations.items()
            },
            "paired_observation_raw_exchange_skew_ms_median": median(
                self.raw_source_skew_samples
            ),
            "paired_observation_clock_corrected_source_skew_ms_median": median(
                self.source_skew_samples
            ),
            "paired_observation_receive_skew_ms_median": median(
                self.receive_skew_samples
            ),
            "bitget_quote_age_ms_median": median(self.bitget_quote_age_samples),
            "mexc_quote_age_ms_median": median(self.mexc_quote_age_samples),
            "source_skew_sample_count": len(self.source_skew_samples),
            "receive_skew_sample_count": len(self.receive_skew_samples),
            "observation_interval_ms": self.observation_interval_ms,
            "paired_base_assets_observed": len(self.last_pair_emitted_ms),
            "bitget_observed_quote_symbols": sorted(
                base for base, values in self.per_symbol_quote_stats.items()
                if values["bitget_ticker_updates"] > 0
            ),
            "mexc_observed_quote_symbols": sorted(
                base for base, values in self.per_symbol_quote_stats.items()
                if values["mexc_ticker_updates"] > 0
            ),
            "paired_quote_symbols": sorted(
                base for base, values in self.per_symbol_quote_stats.items()
                if values["bitget_ticker_updates"] > 0
                and values["mexc_ticker_updates"] > 0
            ),
            "per_symbol_ticker_update_counts": self.per_symbol_quote_stats,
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


async def _consume_mexc_symbol_tickers(
    websocket: Any,
    *,
    state: CaptureState,
    deadline: float,
    connection_id: str,
) -> None:
    """Read MEXC per-contract push.ticker updates while subscriptions are sent."""
    loop = asyncio.get_running_loop()
    while loop.time() < deadline:
        timeout = min(1.0, max(0.05, deadline - loop.time()))
        try:
            message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
        except TimeoutError:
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
            if frame.quote.symbol not in state.mexc_to_pair:
                state.stats["mexc_unselected_ticker_rows_seen"] += 1
                continue
            state.record_quote(
                quote=frame.quote,
                connection_id=connection_id,
                raw_payload=frame.raw,
            )


async def _mexc_ticker_heartbeat(
    websocket: Any,
    *,
    state: CaptureState,
    deadline: float,
) -> None:
    """Keep the MEXC futures socket alive for the entire capture window."""
    loop = asyncio.get_running_loop()
    while loop.time() < deadline:
        await asyncio.sleep(min(15.0, max(0.0, deadline - loop.time())))
        if loop.time() >= deadline:
            return
        await websocket.send('{"method":"ping"}')
        state.stats["mexc_heartbeat_pings"] += 1


async def _run_mexc_symbol_tickers(
    *,
    state: CaptureState,
    deadline: float,
) -> None:
    """Subscribe to per-contract MEXC tickers so each message includes bid1/ask1."""
    loop = asyncio.get_running_loop()
    connection_id = "mexc-symbol-tickers"
    symbols = [pair.mexc.symbol for pair in state.pairs]
    backoff = 1.0

    while loop.time() < deadline:
        reader_task: asyncio.Task[None] | None = None
        heartbeat_task: asyncio.Task[None] | None = None
        try:
            async with connect(
                MEXC_WS_URL,
                open_timeout=15,
                close_timeout=3,
                ping_interval=None,
                max_size=2**23,
                compression=None,
            ) as websocket:
                state.stats["mexc_connections_opened"] += 1
                backoff = 1.0
                reader_task = asyncio.create_task(
                    _consume_mexc_symbol_tickers(
                        websocket,
                        state=state,
                        deadline=deadline,
                        connection_id=connection_id,
                    )
                )
                heartbeat_task = asyncio.create_task(
                    _mexc_ticker_heartbeat(
                        websocket,
                        state=state,
                        deadline=deadline,
                    )
                )
                # Keep the reader draining acknowledgements/data while the
                # subscription loop runs. Heartbeats continue independently
                # throughout warm-up and the full collection window.
                for symbol in symbols:
                    if loop.time() >= deadline:
                        break
                    if reader_task.done():
                        await reader_task
                    await websocket.send(
                        json.dumps(
                            {"method": "sub.ticker", "param": {"symbol": symbol}},
                            separators=(",", ":"),
                        )
                    )
                    state.stats["mexc_symbol_subscription_requests"] = (
                        state.stats.get("mexc_symbol_subscription_requests", 0) + 1
                    )
                    await asyncio.sleep(0.11)
                await asyncio.gather(reader_task, heartbeat_task)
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
        finally:
            pending_tasks = [
                task for task in (reader_task, heartbeat_task)
                if task is not None and not task.done()
            ]
            for task in pending_tasks:
                task.cancel()
            if pending_tasks:
                await asyncio.gather(*pending_tasks, return_exceptions=True)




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
    max_source_skew_ms: int = 60_000,
    max_receive_skew_ms: int = 60_000,
    max_quote_age_ms: int = 120_000,
    observation_interval_ms: int = 60_000,
) -> dict[str, Any]:
    if duration_seconds < 10:
        raise ValueError("duration_seconds must be at least 10")
    if max_symbols < 0:
        raise ValueError("max_symbols must be zero (all) or a positive integer")
    if batch_size < 1 or batch_size > 50:
        raise ValueError("batch_size must be between 1 and 50")
    if min(max_source_skew_ms, max_receive_skew_ms, max_quote_age_ms) < 0:
        raise ValueError("timestamp tolerances must be non-negative")
    if observation_interval_ms < 1:
        raise ValueError("observation_interval_ms must be positive")

    output_dir.mkdir(parents=True, exist_ok=True)
    started_at = time.time_ns() // 1_000_000

    bitget = BitgetPublicAdapter()
    mexc = MexcPublicAdapter()
    bitget_contracts = bitget.contracts()
    mexc_contracts = mexc.contracts()
    bitget_tickers = bitget.tickers()
    mexc_tickers = mexc.tickers()
    universe = build_common_universe(bitget_contracts, mexc_contracts)

    # Calibrate both venue clocks using public server-time endpoints. This
    # distinguishes actual quote-event delay from a fixed inter-venue clock
    # offset before source timestamps are compared.
    bitget_clock = measure_clock_calibration(bitget, Exchange.BITGET)
    mexc_clock = measure_clock_calibration(mexc, Exchange.MEXC)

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
        selected_pairs = tuple(universe.common)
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
        max_quote_age_ms=max_quote_age_ms,
        observation_interval_ms=observation_interval_ms,
        bitget_clock=bitget_clock,
        mexc_clock=mexc_clock,
    )

    bitget_symbols = [pair.bitget.symbol for pair in selected_pairs]
    mexc_symbols = [pair.mexc.symbol for pair in selected_pairs]
    bitget_batches = _chunks(bitget_symbols, batch_size)
    # MEXC does not document a channel-subscription maximum per connection.
    # Use the same conservative batch size and globally pace subscribe messages.
    deadline = asyncio.get_running_loop().time() + duration_seconds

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
    tasks.append(
        asyncio.create_task(
            _run_mexc_symbol_tickers(
                state=state,
                deadline=deadline,
            )
        )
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
        "mexc_connection_batch_count": 1,
        "mexc_stream_mode": "per-contract push.ticker channel with bid1/ask1",
        "mexc_selected_symbol_count": len(mexc_symbols),
        "mexc_symbol_subscription_requests": state.stats.get(
            "mexc_symbol_subscription_requests", 0
        ),
        "max_source_skew_ms": max_source_skew_ms,
        "max_receive_skew_ms": max_receive_skew_ms,
        "max_quote_age_ms": max_quote_age_ms,
        "observation_interval_ms": observation_interval_ms,
        "selection_mode": (
            "all_shared_qualifying_contracts"
            if max_symbols == 0
            else "explicit_diagnostic_top_n_by_weaker_venue_turnover"
        ),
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
        default=0,
        help="0 subscribes all common contracts; positive values select by weaker-venue turnover",
    )
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--max-source-skew-ms", type=int, default=60_000)
    parser.add_argument("--max-receive-skew-ms", type=int, default=60_000)
    parser.add_argument("--max-quote-age-ms", type=int, default=120_000)
    parser.add_argument("--observation-interval-seconds", type=int, default=60)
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
                max_quote_age_ms=args.max_quote_age_ms,
                observation_interval_ms=args.observation_interval_seconds * 1000,
            )
        )
    except (PublicApiError, ValueError, OSError, TimeoutError) as exc:
        print(f"CAPTURE_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
