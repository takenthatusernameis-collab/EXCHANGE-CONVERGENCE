"""Read-only synchronized multi-level order-book capture for Bitget and MEXC.

Uses Bitget Classic v2 books15 full snapshots and MEXC full-depth WebSocket
snapshots. This first depth collector deliberately avoids incremental book
reconstruction; every accepted message must contain both bid and ask arrays.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect

from .adapters import BitgetPublicAdapter, MexcPublicAdapter, PublicApiError
from .models import Exchange, QuantityUnit, as_decimal
from .stream_capture import ClockCalibration, measure_clock_calibration
from .universe import CommonContract, build_common_universe

BITGET_WS_URL = "wss://ws.bitget.com/v2/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge"


@dataclass(frozen=True, slots=True)
class Level:
    price: Decimal
    quantity_native: Decimal
    quantity_base: Decimal
    notional_usdt: Decimal


@dataclass(frozen=True, slots=True)
class DepthSnapshot:
    exchange: Exchange
    symbol: str
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    exchange_timestamp_ms: int
    received_timestamp_ms: int
    sequence: int | None
    action: str


def _levels(rows: Any, contract: CommonContract, exchange: Exchange) -> tuple[Level, ...]:
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{exchange.value} depth side is empty or malformed")
    spec = contract.bitget if exchange is Exchange.BITGET else contract.mexc
    result: list[Level] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise ValueError(f"{exchange.value} depth level must contain price and quantity")
        price = as_decimal(row[0], field_name="depth price")
        quantity = as_decimal(row[1], field_name="depth quantity")
        if price <= 0 or quantity < 0:
            raise ValueError("depth price must be positive and quantity non-negative")
        quantity_base = (
            quantity * spec.contract_size_base
            if spec.quantity_unit is QuantityUnit.CONTRACTS
            else quantity
        )
        result.append(Level(price, quantity, quantity_base, price * quantity_base))
    return tuple(result)


def parse_bitget_books15(
    message: str | bytes,
    *,
    received_timestamp_ms: int,
    pair_by_symbol: dict[str, CommonContract],
) -> tuple[str, str, DepthSnapshot | None, dict[str, Any]]:
    text = message.decode("utf-8") if isinstance(message, bytes) else message
    if text == "pong":
        return "pong", "", None, {"raw": text}
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Bitget depth frame must be a JSON object")
    event = str(payload.get("event", ""))
    arg = payload.get("arg") or {}
    symbol = str(arg.get("instId", ""))
    if event:
        return event, symbol, None, payload
    if arg.get("channel") != "books15":
        return "other", symbol, None, payload
    pair = pair_by_symbol.get(symbol)
    if pair is None:
        return "unselected", symbol, None, payload
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise ValueError("Bitget books15 frame omitted snapshot data")
    row = data[0]
    bids = row.get("bids") or row.get("b")
    asks = row.get("asks") or row.get("a")
    timestamp = row.get("ts") or payload.get("ts")
    if timestamp is None:
        raise ValueError("Bitget depth frame omitted timestamp")
    sequence = row.get("seq")
    snapshot = DepthSnapshot(
        Exchange.BITGET,
        symbol,
        _levels(bids, pair, Exchange.BITGET),
        _levels(asks, pair, Exchange.BITGET),
        int(timestamp),
        received_timestamp_ms,
        int(sequence) if sequence is not None else None,
        str(payload.get("action", "snapshot")),
    )
    return "depth", symbol, snapshot, payload


def parse_mexc_depth_full(
    message: str | bytes,
    *,
    received_timestamp_ms: int,
    pair_by_symbol: dict[str, CommonContract],
) -> tuple[str, str, DepthSnapshot | None, dict[str, Any]]:
    text = message.decode("utf-8") if isinstance(message, bytes) else message
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("MEXC depth frame must be a JSON object")
    channel = str(payload.get("channel", ""))
    symbol = str(payload.get("symbol", ""))
    if channel.startswith("rs."):
        return channel, symbol, None, payload
    if channel not in {"push.depth", "push.depth.full"}:
        return channel or "other", symbol, None, payload
    pair = pair_by_symbol.get(symbol)
    if pair is None:
        return "unselected", symbol, None, payload
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("MEXC full-depth frame omitted data object")
    # MEXC added cts as the matching-engine timestamp; prefer it to the
    # outer stream-server timestamp when present.
    timestamp = data.get("cts") or data.get("timestamp") or payload.get("ts")
    if timestamp is None:
        raise ValueError("MEXC depth frame omitted timestamp")
    snapshot = DepthSnapshot(
        Exchange.MEXC,
        symbol,
        _levels(data.get("bids"), pair, Exchange.MEXC),
        _levels(data.get("asks"), pair, Exchange.MEXC),
        int(timestamp),
        received_timestamp_ms,
        int(data["version"]) if data.get("version") is not None else None,
        channel,
    )
    return "depth", symbol, snapshot, payload


class Jsonl:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a", encoding="utf-8")

    def write(self, row: dict[str, Any]) -> None:
        self.handle.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
        self.handle.flush()

    def close(self) -> None:
        self.handle.close()


def _serialize_book(book: DepthSnapshot) -> dict[str, Any]:
    return {
        "exchange": book.exchange.value,
        "symbol": book.symbol,
        "exchange_timestamp_ms": book.exchange_timestamp_ms,
        "received_timestamp_ms": book.received_timestamp_ms,
        "sequence": book.sequence,
        "action": book.action,
        "bids": [[str(x.price), str(x.quantity_native), str(x.quantity_base)] for x in book.bids],
        "asks": [[str(x.price), str(x.quantity_native), str(x.quantity_base)] for x in book.asks],
    }


def _book_valid(book: DepthSnapshot) -> bool:
    if not book.bids or not book.asks or book.bids[0].price >= book.asks[0].price:
        return False
    if any(book.bids[i].price < book.bids[i + 1].price for i in range(len(book.bids) - 1)):
        return False
    if any(book.asks[i].price > book.asks[i + 1].price for i in range(len(book.asks) - 1)):
        return False
    return True


class DepthState:
    def __init__(
        self,
        pairs: tuple[CommonContract, ...],
        raw: Jsonl,
        snapshots: Jsonl,
        paired: Jsonl,
        bitget_clock: ClockCalibration,
        mexc_clock: ClockCalibration,
        max_age_ms: int,
        max_skew_ms: int,
    ) -> None:
        self.pairs = pairs
        self.raw = raw
        self.snapshots = snapshots
        self.paired = paired
        self.clocks = {Exchange.BITGET: bitget_clock, Exchange.MEXC: mexc_clock}
        self.max_age_ms = max_age_ms
        self.max_skew_ms = max_skew_ms
        self.bitget_pairs = {p.bitget.symbol: p for p in pairs}
        self.mexc_pairs = {p.mexc.symbol: p for p in pairs}
        self.latest: dict[tuple[Exchange, str], DepthSnapshot] = {}
        self.stats: dict[str, int] = {}
        self.age: dict[str, list[int]] = {"bitget": [], "mexc": []}
        self.skew: list[int] = []

    def record(self, exchange: Exchange, event: str, symbol: str, received: int,
               raw_message: str | bytes, book: DepthSnapshot | None, error: str | None = None) -> None:
        raw_text = raw_message.decode("utf-8", errors="replace") if isinstance(raw_message, bytes) else raw_message
        self.raw.write({"exchange": exchange.value, "event": event, "symbol": symbol,
                        "received_timestamp_ms": received, "parse_error": error, "raw_message": raw_text})
        key = f"{exchange.value}_{event}"
        self.stats[key] = self.stats.get(key, 0) + 1
        if book is None:
            return
        if not _book_valid(book):
            self.stats[f"{exchange.value}_invalid_books"] = self.stats.get(f"{exchange.value}_invalid_books", 0) + 1
            return
        self.snapshots.write(_serialize_book(book))
        self.stats[f"{exchange.value}_depth_snapshots"] = self.stats.get(f"{exchange.value}_depth_snapshots", 0) + 1
        self.latest[(exchange, symbol)] = book
        pair = self.bitget_pairs.get(symbol) if exchange is Exchange.BITGET else self.mexc_pairs.get(symbol)
        if pair is None:
            return
        b = self.latest.get((Exchange.BITGET, pair.bitget.symbol))
        m = self.latest.get((Exchange.MEXC, pair.mexc.symbol))
        if b is None or m is None:
            return
        b_event = self.clocks[Exchange.BITGET].to_local_time_ms(b.exchange_timestamp_ms)
        m_event = self.clocks[Exchange.MEXC].to_local_time_ms(m.exchange_timestamp_ms)
        b_age = b.received_timestamp_ms - b_event
        m_age = m.received_timestamp_ms - m_event
        skew = abs(b_event - m_event)
        receive_skew = abs(b.received_timestamp_ms - m.received_timestamp_ms)
        self.age["bitget"].append(b_age)
        self.age["mexc"].append(m_age)
        self.skew.append(skew)
        reasons = []
        if abs(b_age) > self.max_age_ms + self.clocks[Exchange.BITGET].uncertainty_ms:
            reasons.append("bitget_quote_age")
        if abs(m_age) > self.max_age_ms + self.clocks[Exchange.MEXC].uncertainty_ms:
            reasons.append("mexc_quote_age")
        if skew > self.max_skew_ms:
            reasons.append("source_timestamp_skew")
        mid_b = (b.bids[0].price + b.asks[0].price) / 2
        mid_m = (m.bids[0].price + m.asks[0].price) / 2
        signed_spread = Decimal(100) * (mid_b / mid_m).ln()
        self.paired.write({
            "observed_at_local_ms": received,
            "base_asset": pair.base_asset,
            "bitget_symbol": b.symbol,
            "mexc_symbol": m.symbol,
            "bitget_event_local_ms": b_event,
            "mexc_event_local_ms": m_event,
            "bitget_quote_age_ms": b_age,
            "mexc_quote_age_ms": m_age,
            "source_timestamp_skew_ms": skew,
            "receive_timestamp_skew_ms": receive_skew,
            "signed_log_mid_spread_pct": str(signed_spread),
            "bitget_best_bid": str(b.bids[0].price),
            "bitget_best_ask": str(b.asks[0].price),
            "mexc_best_bid": str(m.bids[0].price),
            "mexc_best_ask": str(m.asks[0].price),
            "bitget_bid_depth_base_top15": str(sum(x.quantity_base for x in b.bids[:15])),
            "bitget_ask_depth_base_top15": str(sum(x.quantity_base for x in b.asks[:15])),
            "mexc_bid_depth_base_top20": str(sum(x.quantity_base for x in m.bids[:20])),
            "mexc_ask_depth_base_top20": str(sum(x.quantity_base for x in m.asks[:20])),
            "bitget_bid_depth_usdt_top15": str(sum(x.notional_usdt for x in b.bids[:15])),
            "bitget_ask_depth_usdt_top15": str(sum(x.notional_usdt for x in b.asks[:15])),
            "mexc_bid_depth_usdt_top20": str(sum(x.notional_usdt for x in m.bids[:20])),
            "mexc_ask_depth_usdt_top20": str(sum(x.notional_usdt for x in m.asks[:20])),
            "data_quality_pass": not reasons,
            "data_quality_reasons": reasons,
        })
        self.stats["paired_depth_observations"] = self.stats.get("paired_depth_observations", 0) + 1
        if not reasons:
            self.stats["paired_depth_quality_pass"] = self.stats.get("paired_depth_quality_pass", 0) + 1
        else:
            self.stats["paired_depth_quality_fail"] = self.stats.get("paired_depth_quality_fail", 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "stats": self.stats,
            "median_bitget_quote_age_ms": statistics.median(self.age["bitget"]) if self.age["bitget"] else None,
            "median_mexc_quote_age_ms": statistics.median(self.age["mexc"]) if self.age["mexc"] else None,
            "median_source_timestamp_skew_ms": statistics.median(self.skew) if self.skew else None,
            "clock_calibrations": {
                key.value: {"offset_ms": value.offset_ms, "rtt_ms": value.round_trip_ms,
                            "uncertainty_ms": value.uncertainty_ms}
                for key, value in self.clocks.items()
            },
        }


async def _run_bitget(pairs: tuple[CommonContract, ...], state: DepthState, deadline: float) -> None:
    symbols = [p.bitget.symbol for p in pairs]
    while asyncio.get_running_loop().time() < deadline:
        try:
            async with connect(BITGET_WS_URL, open_timeout=15, close_timeout=3,
                               ping_interval=None, max_size=2**23, compression=None) as ws:
                args = [{"instType": "USDT-FUTURES", "channel": "books15", "instId": s} for s in symbols]
                await ws.send(json.dumps({"op": "subscribe", "args": args}, separators=(",", ":")))
                next_ping = asyncio.get_running_loop().time() + 25
                while asyncio.get_running_loop().time() < deadline:
                    try:
                        message = await asyncio.wait_for(ws.recv(), timeout=min(1, max(.05, next_ping - asyncio.get_running_loop().time())))
                    except TimeoutError:
                        if asyncio.get_running_loop().time() >= next_ping:
                            await ws.send("ping")
                            next_ping = asyncio.get_running_loop().time() + 25
                        continue
                    received = time.time_ns() // 1_000_000
                    try:
                        event, symbol, book, raw = parse_bitget_books15(message, received_timestamp_ms=received, pair_by_symbol=state.bitget_pairs)
                        state.record(Exchange.BITGET, event, symbol, received, message, book)
                    except Exception as exc:
                        state.record(Exchange.BITGET, "parse_error", "", received, message, None, f"{type(exc).__name__}: {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["bitget_connection_errors"] = state.stats.get("bitget_connection_errors", 0) + 1
            state.raw.write({"exchange": "bitget", "event": "connection_error", "error": str(exc)})
            await asyncio.sleep(1)


async def _run_mexc(pairs: tuple[CommonContract, ...], state: DepthState, deadline: float) -> None:
    symbols = [p.mexc.symbol for p in pairs]
    while asyncio.get_running_loop().time() < deadline:
        try:
            async with connect(MEXC_WS_URL, open_timeout=15, close_timeout=3,
                               ping_interval=None, max_size=2**23, compression=None) as ws:
                for symbol in symbols:
                    await ws.send(json.dumps({"method": "sub.depth.full", "param": {"symbol": symbol, "limit": 20}},
                                              separators=(",", ":")))
                    await asyncio.sleep(.11)
                next_ping = asyncio.get_running_loop().time() + 15
                while asyncio.get_running_loop().time() < deadline:
                    try:
                        message = await asyncio.wait_for(ws.recv(), timeout=min(1, max(.05, next_ping - asyncio.get_running_loop().time())))
                    except TimeoutError:
                        if asyncio.get_running_loop().time() >= next_ping:
                            await ws.send('{"method":"ping"}')
                            next_ping = asyncio.get_running_loop().time() + 15
                        continue
                    received = time.time_ns() // 1_000_000
                    try:
                        event, symbol, book, raw = parse_mexc_depth_full(message, received_timestamp_ms=received, pair_by_symbol=state.mexc_pairs)
                        state.record(Exchange.MEXC, event, symbol, received, message, book)
                    except Exception as exc:
                        state.record(Exchange.MEXC, "parse_error", "", received, message, None, f"{type(exc).__name__}: {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["mexc_connection_errors"] = state.stats.get("mexc_connection_errors", 0) + 1
            state.raw.write({"exchange": "mexc", "event": "connection_error", "error": str(exc)})
            await asyncio.sleep(1)


async def run_depth_capture(output_dir: Path, duration_seconds: int = 60,
                            max_symbols: int = 10, max_age_ms: int = 1500,
                            max_skew_ms: int = 1500) -> dict[str, Any]:
    if duration_seconds < 10 or max_symbols < 1:
        raise ValueError("duration_seconds must be >=10 and max_symbols >=1")
    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.time_ns() // 1_000_000
    bitget, mexc = BitgetPublicAdapter(), MexcPublicAdapter()
    b_contracts, m_contracts = bitget.contracts(), mexc.contracts()
    b_tickers, m_tickers = bitget.tickers(), mexc.tickers()
    universe = build_common_universe(b_contracts, m_contracts)
    b_clock = measure_clock_calibration(bitget, Exchange.BITGET)
    m_clock = measure_clock_calibration(mexc, Exchange.MEXC)
    ranked = []
    for pair in universe.common:
        bt = b_tickers.get(pair.bitget.symbol)
        mt = m_tickers.get(pair.mexc.symbol)
        if bt and mt:
            ranked.append((min(bt.turnover_24h_usdt, mt.turnover_24h_usdt), pair))
    ranked.sort(key=lambda x: x[0], reverse=True)
    selected = tuple(pair for _, pair in ranked[:max_symbols])
    raw = Jsonl(output_dir / "raw_depth_events.jsonl")
    snapshots = Jsonl(output_dir / "depth_snapshots.jsonl")
    paired = Jsonl(output_dir / "paired_depth_observations.jsonl")
    state = DepthState(selected, raw, snapshots, paired, b_clock, m_clock, max_age_ms, max_skew_ms)
    deadline = asyncio.get_running_loop().time() + duration_seconds
    tasks = [asyncio.create_task(_run_bitget(selected, state, deadline)),
             asyncio.create_task(_run_mexc(selected, state, deadline))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raw.close()
        snapshots.close()
        paired.close()
    completed = time.time_ns() // 1_000_000
    summary = {
        "started_at_utc_ms": started,
        "completed_at_utc_ms": completed,
        "elapsed_seconds": round((completed - started) / 1000, 3),
        "data_scope": "public full-depth WebSocket snapshots; Bitget books15 and MEXC depth.full limit20",
        "common_universe_count": len(universe.common),
        "selected_symbol_count": len(selected),
        "selected_symbols": [p.base_asset for p in selected],
        "max_quote_age_ms": max_age_ms,
        "max_source_skew_ms": max_skew_ms,
        **state.summary(),
        "limitation": "Snapshot depth only; no order placement, no simulated fills, no incremental MEXC book reconstruction.",
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("depth-capture-output"))
    parser.add_argument("--duration-seconds", type=int, default=60)
    parser.add_argument("--max-symbols", type=int, default=5)
    parser.add_argument("--max-quote-age-ms", type=int, default=1500)
    parser.add_argument("--max-source-skew-ms", type=int, default=1500)
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(run_depth_capture(args.output_dir, args.duration_seconds,
                                                args.max_symbols, args.max_quote_age_ms,
                                                args.max_source_skew_ms))
    except (PublicApiError, ValueError, OSError, TimeoutError) as exc:
        print(f"DEPTH_CAPTURE_FAILED: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
