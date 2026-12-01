"""Read-only, low-frequency depth screening across the complete shared universe."""
from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import json
import statistics
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect

from .adapters import BitgetPublicAdapter, MexcPublicAdapter, PublicApiError
from .depth_protocols import parse_mexc_depth_full_protobuf
from .models import Exchange, QuantityUnit, as_decimal
from .stream_capture import ClockCalibration, measure_clock_calibration
from .universe import CommonContract, UniverseBuild, build_common_universe

BITGET_WS_URL = "wss://ws.bitget.com/v2/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge?Trans-Protocol=Protobuf"
MEXC_MAX_SUBSCRIPTIONS_PER_CONNECTION = 100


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


def _levels(
    rows: Any, contract: CommonContract, exchange: Exchange
) -> tuple[Level, ...]:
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
    if isinstance(message, bytes) and not message.lstrip().startswith(b"{"):
        frame = parse_mexc_depth_full_protobuf(
            message,
            expected_symbol=None,
            received_timestamp_ms=received_timestamp_ms,
        )
        pair = pair_by_symbol.get(frame.symbol)
        if pair is None:
            return "unselected", frame.symbol, None, {"protobuf": True}
        snapshot = DepthSnapshot(
            Exchange.MEXC,
            frame.symbol,
            _levels([list(level) for level in frame.bids], pair, Exchange.MEXC),
            _levels([list(level) for level in frame.asks], pair, Exchange.MEXC),
            frame.timestamp_ms,
            received_timestamp_ms,
            frame.version,
            "push.depth.full",
        )
        return "depth", frame.symbol, snapshot, {"protobuf": True, "channel": "push.depth.full"}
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


def _qualifies(spec: Any) -> bool:
    return (
        spec.is_perpetual
        and spec.is_linear
        and spec.quote_asset.upper() == "USDT"
        and spec.settle_asset.upper() == "USDT"
    )


def _write_universe_files(
    output_dir: Path,
    *,
    bitget_contracts: tuple[Any, ...],
    mexc_contracts: tuple[Any, ...],
    mexc_country_contracts: tuple[Any, ...],
    universe: UniverseBuild,
    selected: tuple[CommonContract, ...],
) -> None:
    country_by_symbol = {spec.symbol: spec for spec in mexc_country_contracts}
    common_by_bitget = {p.bitget.symbol: p.mexc.symbol for p in universe.common}
    common_by_mexc = {p.mexc.symbol: p.bitget.symbol for p in universe.common}
    ambiguous = set(universe.ambiguous_keys)
    fields = [
        "exchange", "symbol", "base_asset", "quote_asset", "settle_asset",
        "is_perpetual", "is_linear", "quantity_unit", "contract_size_base",
        "min_order_qty_native", "qty_step_native", "min_notional_usdt",
        "tick_size", "maker_fee_rate", "taker_fee_rate", "status",
        "api_trading_allowed", "country_overlay_present", "country_overlay_status",
        "country_overlay_api_trading_allowed", "qualified_usdt_linear_perpetual",
        "common_counterpart_symbol", "qualification_or_matching_status",
    ]
    inventory_rows: list[dict[str, Any]] = []
    for spec in (*bitget_contracts, *mexc_contracts):
        qualifies = _qualifies(spec)
        counterpart = (
            common_by_bitget.get(spec.symbol)
            if spec.exchange is Exchange.BITGET
            else common_by_mexc.get(spec.symbol)
        )
        if not spec.is_perpetual:
            reason = "not_perpetual"
        elif not spec.is_linear:
            reason = "not_linear"
        elif spec.quote_asset.upper() != "USDT":
            reason = "quote_not_USDT"
        elif spec.settle_asset.upper() != "USDT":
            reason = "settlement_not_USDT"
        elif spec.canonical_key in ambiguous:
            reason = "ambiguous_identity_quarantined"
        elif counterpart is None:
            reason = "qualifies_on_this_venue_but_not_shared"
        else:
            reason = "shared_common_universe"
        country_overlay = (
            country_by_symbol.get(spec.symbol)
            if spec.exchange is Exchange.MEXC
            else None
        )
        inventory_rows.append({
            "exchange": spec.exchange.value,
            "symbol": spec.symbol,
            "base_asset": spec.base_asset,
            "quote_asset": spec.quote_asset,
            "settle_asset": spec.settle_asset,
            "is_perpetual": spec.is_perpetual,
            "is_linear": spec.is_linear,
            "quantity_unit": spec.quantity_unit.value,
            "contract_size_base": str(spec.contract_size_base),
            "min_order_qty_native": str(spec.min_order_qty),
            "qty_step_native": str(spec.qty_step),
            "min_notional_usdt": (
                str(spec.min_notional_usdt)
                if spec.min_notional_usdt is not None
                else ""
            ),
            "tick_size": str(spec.tick_size),
            "maker_fee_rate": str(spec.maker_fee_rate),
            "taker_fee_rate": str(spec.taker_fee_rate),
            "status": spec.status,
            "api_trading_allowed": spec.api_trading_allowed,
            "country_overlay_present": country_overlay is not None,
            "country_overlay_status": (
                country_overlay.status if country_overlay is not None else ""
            ),
            "country_overlay_api_trading_allowed": (
                country_overlay.api_trading_allowed
                if country_overlay is not None
                else ""
            ),
            "qualified_usdt_linear_perpetual": qualifies,
            "common_counterpart_symbol": counterpart or "",
            "qualification_or_matching_status": reason,
        })
    with (output_dir / "venue_contract_inventory.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(inventory_rows)

    country_rows = []
    global_symbols = {spec.symbol for spec in mexc_contracts}
    for spec in mexc_country_contracts:
        country_rows.append({
            "symbol": spec.symbol,
            "base_asset": spec.base_asset,
            "quote_asset": spec.quote_asset,
            "settle_asset": spec.settle_asset,
            "is_perpetual": spec.is_perpetual,
            "is_linear": spec.is_linear,
            "status": spec.status,
            "api_trading_allowed": spec.api_trading_allowed,
            "present_in_global_catalog": spec.symbol in global_symbols,
        })
    with (output_dir / "mexc_country_contract_inventory.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        country_fields = [
            "symbol", "base_asset", "quote_asset", "settle_asset",
            "is_perpetual", "is_linear", "status", "api_trading_allowed",
            "present_in_global_catalog",
        ]
        writer = csv.DictWriter(handle, fieldnames=country_fields)
        writer.writeheader()
        writer.writerows(country_rows)

    selected_symbols = {p.bitget.symbol for p in selected}
    common_fields = [
        "base_asset", "quote_asset", "settle_asset", "bitget_symbol",
        "mexc_symbol", "bitget_status", "mexc_status",
        "bitget_api_trading_allowed", "mexc_api_trading_allowed",
        "selected_for_capture",
    ]
    with (output_dir / "common_universe.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=common_fields)
        writer.writeheader()
        for pair in universe.common:
            writer.writerow({
                "base_asset": pair.base_asset,
                "quote_asset": pair.quote_asset,
                "settle_asset": pair.settle_asset,
                "bitget_symbol": pair.bitget.symbol,
                "mexc_symbol": pair.mexc.symbol,
                "bitget_status": pair.bitget.status,
                "mexc_status": pair.mexc.status,
                "bitget_api_trading_allowed": pair.bitget.api_trading_allowed,
                "mexc_api_trading_allowed": pair.mexc.api_trading_allowed,
                "selected_for_capture": pair.bitget.symbol in selected_symbols,
            })

    unmatched_fields = [
        "exchange", "symbol", "base_asset", "quote_asset", "settle_asset",
        "status", "reason",
    ]
    unmatched_rows = []
    for venue, rows in (
        ("bitget", universe.unmatched_bitget),
        ("mexc", universe.unmatched_mexc),
    ):
        for spec in rows:
            unmatched_rows.append({
                "exchange": venue,
                "symbol": spec.symbol,
                "base_asset": spec.base_asset,
                "quote_asset": spec.quote_asset,
                "settle_asset": spec.settle_asset,
                "status": spec.status,
                "reason": "qualifying perpetual has no unique matching contract on other venue",
            })
    for key in universe.ambiguous_keys:
        unmatched_rows.append({
            "exchange": "both",
            "symbol": "",
            "base_asset": key[0],
            "quote_asset": key[1],
            "settle_asset": key[2],
            "status": "",
            "reason": "ambiguous canonical identity; quarantined",
        })
    with (output_dir / "unmatched_and_ambiguous.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=unmatched_fields)
        writer.writeheader()
        writer.writerows(unmatched_rows)


class Jsonl:
    def __init__(self, path: Path, flush_every: int = 50) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a", encoding="utf-8")
        self.flush_every = flush_every
        self.pending = 0

    def write(self, row: dict[str, Any]) -> None:
        self.handle.write(
            json.dumps(row, separators=(",", ":"), default=str) + "\n"
        )
        self.pending += 1
        if self.pending >= self.flush_every:
            self.handle.flush()
            self.pending = 0

    def close(self) -> None:
        self.handle.flush()
        self.handle.close()


def _serialize_book(book: DepthSnapshot) -> dict[str, Any]:
    return {
        "exchange": book.exchange.value,
        "symbol": book.symbol,
        "exchange_timestamp_ms": book.exchange_timestamp_ms,
        "received_timestamp_ms": book.received_timestamp_ms,
        "sequence": book.sequence,
        "action": book.action,
        "bids": [
            [str(x.price), str(x.quantity_native), str(x.quantity_base)]
            for x in book.bids
        ],
        "asks": [
            [str(x.price), str(x.quantity_native), str(x.quantity_base)]
            for x in book.asks
        ],
    }


def _book_valid(book: DepthSnapshot) -> bool:
    if not book.bids or not book.asks or book.bids[0].price >= book.asks[0].price:
        return False
    if any(
        book.bids[i].price < book.bids[i + 1].price
        for i in range(len(book.bids) - 1)
    ):
        return False
    if any(
        book.asks[i].price > book.asks[i + 1].price
        for i in range(len(book.asks) - 1)
    ):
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
        observation_interval_ms: int,
    ) -> None:
        self.pairs = pairs
        self.raw = raw
        self.snapshots = snapshots
        self.paired = paired
        self.clocks = {
            Exchange.BITGET: bitget_clock,
            Exchange.MEXC: mexc_clock,
        }
        self.max_age_ms = max_age_ms
        self.max_skew_ms = max_skew_ms
        self.observation_interval_ms = observation_interval_ms
        self.last_emitted_ms: dict[str, int] = {}
        self.per_symbol_stats: dict[str, dict[str, int]] = {}
        self.bitget_subscription_acks: set[str] = set()
        # MEXC's documented rs.sub.depth.full ACK is connection-level and
        # does not carry a symbol; count ACK frames, do not misattribute them.
        self.mexc_subscription_ack_frames = 0
        self.mexc_subscription_error_frames = 0
        self.bitget_subscription_errors: set[str] = set()
        self.mexc_subscription_errors: set[str] = set()
        self.per_symbol_capture_stats: dict[str, dict[str, int]] = {}
        self.bitget_pairs = {p.bitget.symbol: p for p in pairs}
        self.mexc_pairs = {p.mexc.symbol: p for p in pairs}
        self.latest: dict[tuple[Exchange, str], DepthSnapshot] = {}
        self.stats: dict[str, int] = {}
        self.age: dict[str, list[int]] = {"bitget": [], "mexc": []}
        self.skew: list[int] = []

    def record(
        self,
        exchange: Exchange,
        event: str,
        symbol: str,
        received: int,
        raw_message: str | bytes,
        book: DepthSnapshot | None,
        error: str | None = None,
    ) -> None:
        raw_fields = (
            {"raw_message_base64": base64.b64encode(raw_message).decode("ascii")}
            if isinstance(raw_message, bytes)
            else {"raw_message": raw_message}
        )
        self.raw.write({
            "exchange": exchange.value,
            "event": event,
            "symbol": symbol,
            "received_timestamp_ms": received,
            "parse_error": error,
            **raw_fields,
        })
        key = f"{exchange.value}_{event}"
        self.stats[key] = self.stats.get(key, 0) + 1

        if exchange is Exchange.BITGET:
            if event == "subscribe" and symbol:
                self.bitget_subscription_acks.add(symbol)
            if event in {"error", "rs.error"} and symbol:
                self.bitget_subscription_errors.add(symbol)
        else:
            if event == "rs.sub.depth.full":
                self.mexc_subscription_ack_frames += 1
            if event == "rs.error":
                self.mexc_subscription_error_frames += 1
                if symbol:
                    self.mexc_subscription_errors.add(symbol)

        if book is None:
            return
        if not _book_valid(book):
            key = f"{exchange.value}_invalid_books"
            self.stats[key] = self.stats.get(key, 0) + 1
            return
        self.snapshots.write(_serialize_book(book))
        key = f"{exchange.value}_depth_snapshots"
        self.stats[key] = self.stats.get(key, 0) + 1
        self.latest[(exchange, symbol)] = book
        pair = (
            self.bitget_pairs.get(symbol)
            if exchange is Exchange.BITGET
            else self.mexc_pairs.get(symbol)
        )
        if pair is not None:
            per_symbol = self.per_symbol_capture_stats.setdefault(
                pair.base_asset,
                {"bitget_depth_snapshots": 0, "mexc_depth_snapshots": 0},
            )
            key = (
                "bitget_depth_snapshots"
                if exchange is Exchange.BITGET
                else "mexc_depth_snapshots"
            )
            per_symbol[key] += 1

    def emit_due(self, now_ms: int) -> None:
        """Emit at most one paired screening observation per asset per interval."""
        for pair in self.pairs:
            base = pair.base_asset
            previous = self.last_emitted_ms.get(base, 0)
            if previous and now_ms - previous < self.observation_interval_ms:
                continue
            bitget = self.latest.get((Exchange.BITGET, pair.bitget.symbol))
            mexc = self.latest.get((Exchange.MEXC, pair.mexc.symbol))
            if bitget is None or mexc is None:
                continue

            bitget_clock = self.clocks[Exchange.BITGET]
            mexc_clock = self.clocks[Exchange.MEXC]
            bitget_event = bitget_clock.to_local_time_ms(
                bitget.exchange_timestamp_ms
            )
            mexc_event = mexc_clock.to_local_time_ms(
                mexc.exchange_timestamp_ms
            )
            # Age is calculated at observation time, not just at message receipt.
            bitget_age = now_ms - bitget_event
            mexc_age = now_ms - mexc_event
            bitget_delivery_lag = bitget.received_timestamp_ms - bitget_event
            mexc_delivery_lag = mexc.received_timestamp_ms - mexc_event
            source_skew = abs(bitget_event - mexc_event)
            receive_skew = abs(
                bitget.received_timestamp_ms - mexc.received_timestamp_ms
            )
            self.age["bitget"].append(bitget_age)
            self.age["mexc"].append(mexc_age)
            self.skew.append(source_skew)

            reasons: list[str] = []
            if (
                bitget_age > self.max_age_ms
                or bitget_age < -bitget_clock.uncertainty_ms
            ):
                reasons.append("bitget_screening_book_age_outside_tolerance")
            if (
                mexc_age > self.max_age_ms
                or mexc_age < -mexc_clock.uncertainty_ms
            ):
                reasons.append("mexc_screening_book_age_outside_tolerance")
            if source_skew > self.max_skew_ms:
                reasons.append("screening_pair_timestamp_skew_outside_tolerance")

            bitget_mid = (bitget.bids[0].price + bitget.asks[0].price) / 2
            mexc_mid = (mexc.bids[0].price + mexc.asks[0].price) / 2
            spread = Decimal(100) * (bitget_mid / mexc_mid).ln()
            self.paired.write({
                "observed_at_local_ms": now_ms,
                "base_asset": base,
                "bitget_symbol": bitget.symbol,
                "mexc_symbol": mexc.symbol,
                "bitget_event_local_ms": bitget_event,
                "mexc_event_local_ms": mexc_event,
                "bitget_snapshot_received_ms": bitget.received_timestamp_ms,
                "mexc_snapshot_received_ms": mexc.received_timestamp_ms,
                "bitget_quote_age_ms": bitget_age,
                "mexc_quote_age_ms": mexc_age,
                "bitget_delivery_lag_ms": bitget_delivery_lag,
                "mexc_delivery_lag_ms": mexc_delivery_lag,
                "source_timestamp_skew_ms": source_skew,
                "receive_timestamp_skew_ms": receive_skew,
                "bitget_sequence": bitget.sequence,
                "mexc_version": mexc.sequence,
                "bitget_best_bid": str(bitget.bids[0].price),
                "bitget_best_ask": str(bitget.asks[0].price),
                "mexc_best_bid": str(mexc.bids[0].price),
                "mexc_best_ask": str(mexc.asks[0].price),
                "signed_log_mid_spread_pct": str(spread),
                "bitget_bid_depth_base_top15": str(
                    sum(x.quantity_base for x in bitget.bids[:15])
                ),
                "bitget_ask_depth_base_top15": str(
                    sum(x.quantity_base for x in bitget.asks[:15])
                ),
                "mexc_bid_depth_base_top20": str(
                    sum(x.quantity_base for x in mexc.bids[:20])
                ),
                "mexc_ask_depth_base_top20": str(
                    sum(x.quantity_base for x in mexc.asks[:20])
                ),
                "bitget_bid_depth_usdt_top15": str(
                    sum(x.notional_usdt for x in bitget.bids[:15])
                ),
                "bitget_ask_depth_usdt_top15": str(
                    sum(x.notional_usdt for x in bitget.asks[:15])
                ),
                "mexc_bid_depth_usdt_top20": str(
                    sum(x.notional_usdt for x in mexc.bids[:20])
                ),
                "mexc_ask_depth_usdt_top20": str(
                    sum(x.notional_usdt for x in mexc.asks[:20])
                ),
                "data_quality_pass": not reasons,
                "data_quality_reasons": reasons,
            })
            self.last_emitted_ms[base] = now_ms
            stats = self.per_symbol_stats.setdefault(
                base, {"observations": 0, "quality_pass": 0, "quality_fail": 0}
            )
            stats["observations"] += 1
            stats["quality_pass" if not reasons else "quality_fail"] += 1
            self.stats["paired_depth_observations"] = (
                self.stats.get("paired_depth_observations", 0) + 1
            )
            stat_key = (
                "paired_depth_quality_pass" if not reasons
                else "paired_depth_quality_fail"
            )
            self.stats[stat_key] = self.stats.get(stat_key, 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "stats": self.stats,
            "median_bitget_book_age_ms": (
                statistics.median(self.age["bitget"]) if self.age["bitget"] else None
            ),
            "median_mexc_book_age_ms": (
                statistics.median(self.age["mexc"]) if self.age["mexc"] else None
            ),
            "median_source_timestamp_skew_ms": (
                statistics.median(self.skew) if self.skew else None
            ),
            "clock_calibrations": {
                key.value: {
                    "offset_ms": value.offset_ms,
                    "rtt_ms": value.round_trip_ms,
                    "uncertainty_ms": value.uncertainty_ms,
                }
                for key, value in self.clocks.items()
            },
            "selected_pair_count": len(self.pairs),
            "bitget_subscription_ack_count": len(self.bitget_subscription_acks),
            "bitget_subscription_unconfirmed_symbols": sorted(
                set(self.bitget_pairs) - self.bitget_subscription_acks
            ),
            "mexc_subscription_ack_frames": self.mexc_subscription_ack_frames,
            "mexc_subscription_error_frames": self.mexc_subscription_error_frames,
            "mexc_subscription_ack_scope": (
                "MEXC rs.sub.depth.full ACK is not symbol-scoped in the documented response; "
                "per-symbol depth snapshot reception is the coverage indicator"
            ),
            "bitget_subscription_error_count": len(self.bitget_subscription_errors),
            "mexc_subscription_error_symbols": sorted(self.mexc_subscription_errors),
            "mexc_observed_depth_symbols": sorted(
                base for base, values in self.per_symbol_capture_stats.items()
                if values["mexc_depth_snapshots"] > 0
            ),
            "bitget_observed_depth_symbols": sorted(
                base for base, values in self.per_symbol_capture_stats.items()
                if values["bitget_depth_snapshots"] > 0
            ),
            "paired_depth_capture_symbols": sorted(
                base for base, values in self.per_symbol_capture_stats.items()
                if values["bitget_depth_snapshots"] > 0
                and values["mexc_depth_snapshots"] > 0
            ),
            "bitget_no_depth_snapshot_symbols": sorted(
                pair.base_asset for pair in self.pairs
                if self.per_symbol_capture_stats.get(pair.base_asset, {}).get(
                    "bitget_depth_snapshots", 0
                ) == 0
            ),
            "mexc_no_depth_snapshot_symbols": sorted(
                pair.base_asset for pair in self.pairs
                if self.per_symbol_capture_stats.get(pair.base_asset, {}).get(
                    "mexc_depth_snapshots", 0
                ) == 0
            ),
            "no_paired_depth_snapshot_symbols": sorted(
                pair.base_asset for pair in self.pairs
                if (
                    self.per_symbol_capture_stats.get(pair.base_asset, {}).get(
                        "bitget_depth_snapshots", 0
                    ) == 0
                    or self.per_symbol_capture_stats.get(pair.base_asset, {}).get(
                        "mexc_depth_snapshots", 0
                    ) == 0
                )
            ),
            "per_symbol_depth_snapshot_counts": self.per_symbol_capture_stats,
            "per_symbol_observations": self.per_symbol_stats,
        }


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[index:index + size] for index in range(0, len(items), size)]


async def _run_bitget_batch(
    symbols: list[str],
    state: DepthState,
    deadline: float,
    connection_number: int,
) -> None:
    loop = asyncio.get_running_loop()
    connection_id = f"bitget-depth-{connection_number}"
    while loop.time() < deadline:
        try:
            async with connect(
                BITGET_WS_URL,
                open_timeout=15,
                close_timeout=3,
                ping_interval=None,
                max_size=2**23,
                compression=None,
            ) as websocket:
                args = [
                    {
                        "instType": "USDT-FUTURES",
                        "channel": "books15",
                        "instId": symbol,
                    }
                    for symbol in symbols
                ]
                await websocket.send(
                    json.dumps({"op": "subscribe", "args": args}, separators=(",", ":"))
                )
                state.stats["bitget_subscription_requests"] = (
                    state.stats.get("bitget_subscription_requests", 0) + len(symbols)
                )
                next_ping = loop.time() + 25
                while loop.time() < deadline:
                    try:
                        timeout = min(
                            1.0,
                            max(0.05, next_ping - loop.time()),
                            max(0.05, deadline - loop.time()),
                        )
                        message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
                    except TimeoutError:
                        if loop.time() >= next_ping:
                            await websocket.send("ping")
                            next_ping = loop.time() + 25
                        continue
                    received = time.time_ns() // 1_000_000
                    try:
                        event, symbol, book, _ = parse_bitget_books15(
                            message,
                            received_timestamp_ms=received,
                            pair_by_symbol=state.bitget_pairs,
                        )
                        state.record(
                            Exchange.BITGET, event, symbol, received, message, book
                        )
                    except Exception as exc:
                        state.record(
                            Exchange.BITGET, "parse_error", "", received, message,
                            None, f"{type(exc).__name__}: {exc}",
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["bitget_connection_errors"] = (
                state.stats.get("bitget_connection_errors", 0) + 1
            )
            state.raw.write({
                "exchange": "bitget",
                "event": "connection_error",
                "connection": connection_id,
                "error": str(exc),
            })
            await asyncio.sleep(min(2.0, max(0.0, deadline - loop.time())))


async def _run_mexc(
    pairs: tuple[CommonContract, ...],
    state: DepthState,
    deadline: float,
    shard_index: int,
) -> None:
    symbols = [pair.mexc.symbol for pair in pairs]
    loop = asyncio.get_running_loop()
    while loop.time() < deadline:
        try:
            async with connect(
                MEXC_WS_URL,
                open_timeout=15,
                close_timeout=3,
                ping_interval=None,
                max_size=2**23,
                compression=None,
            ) as websocket:
                # The MEXC contract WS disconnects after 60s without a ping.
                # Subscribing all common contracts at 110ms each takes about
                # 56s; heartbeat pings must run during this subscription phase.
                next_ping = loop.time() + 15
                for symbol in symbols:
                    await websocket.send(json.dumps({
                        "method": "sub.depth.full",
                        "param": {"symbol": symbol, "limit": 20},
                    }, separators=(",", ":")))
                    state.stats["mexc_subscription_requests"] = (
                        state.stats.get("mexc_subscription_requests", 0) + 1
                    )
                    await asyncio.sleep(0.11)
                    if loop.time() >= next_ping:
                        await websocket.send('{"method":"ping"}')
                        state.stats["mexc_heartbeat_pings"] = (
                            state.stats.get("mexc_heartbeat_pings", 0) + 1
                        )
                        next_ping = loop.time() + 15
                while loop.time() < deadline:
                    try:
                        timeout = min(
                            1.0,
                            max(0.05, next_ping - loop.time()),
                            max(0.05, deadline - loop.time()),
                        )
                        message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
                    except TimeoutError:
                        if loop.time() >= next_ping:
                            await websocket.send('{"method":"ping"}')
                            next_ping = loop.time() + 15
                        continue
                    received = time.time_ns() // 1_000_000
                    try:
                        event, symbol, book, _ = parse_mexc_depth_full(
                            message,
                            received_timestamp_ms=received,
                            pair_by_symbol=state.mexc_pairs,
                        )
                        state.record(
                            Exchange.MEXC, event, symbol, received, message, book
                        )
                    except Exception as exc:
                        state.record(
                            Exchange.MEXC, "parse_error", "", received, message,
                            None, f"{type(exc).__name__}: {exc}",
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.stats["mexc_connection_errors"] = (
                state.stats.get("mexc_connection_errors", 0) + 1
            )
            state.raw.write({
                "exchange": "mexc",
                "event": "connection_error",
                "shard_index": shard_index,
                "shard_symbol_count": len(symbols),
                "error": str(exc),
            })
            await asyncio.sleep(min(2.0, max(0.0, deadline - loop.time())))


async def _run_periodic_sampler(
    state: DepthState,
    deadline: float,
    observation_interval_ms: int,
) -> None:
    """Emit screening observations on cadence without sleeping beyond capture deadline."""
    loop = asyncio.get_running_loop()
    interval_seconds = observation_interval_ms / 1000
    next_sample = loop.time() + interval_seconds
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return
        delay = min(max(0.0, next_sample - loop.time()), remaining)
        if delay:
            await asyncio.sleep(delay)
        if loop.time() >= deadline:
            return
        state.emit_due(time.time_ns() // 1_000_000)
        next_sample += interval_seconds


async def run_depth_capture(
    output_dir: Path,
    duration_seconds: int = 300,
    max_symbols: int = 0,
    max_age_ms: int = 120_000,
    max_skew_ms: int = 60_000,
    observation_interval_ms: int = 60_000,
) -> dict[str, Any]:
    if duration_seconds < 10 or max_symbols < 0:
        raise ValueError(
            "duration_seconds must be >=10 and max_symbols must be 0 (all) or positive"
        )
    if min(max_age_ms, max_skew_ms) < 0 or observation_interval_ms < 1:
        raise ValueError("screening tolerances must be non-negative and interval positive")

    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.time_ns() // 1_000_000
    bitget, mexc = BitgetPublicAdapter(), MexcPublicAdapter()
    bitget_contracts = bitget.contracts()
    mexc_contracts = mexc.contracts()
    mexc_country_contracts = mexc.country_contracts()
    bitget_tickers, mexc_tickers = bitget.tickers(), mexc.tickers()
    universe = build_common_universe(bitget_contracts, mexc_contracts)
    bitget_clock = measure_clock_calibration(bitget, Exchange.BITGET)
    mexc_clock = measure_clock_calibration(mexc, Exchange.MEXC)

    ranked: list[tuple[Decimal, CommonContract]] = []
    for pair in universe.common:
        bitget_ticker = bitget_tickers.get(pair.bitget.symbol)
        mexc_ticker = mexc_tickers.get(pair.mexc.symbol)
        if bitget_ticker is not None and mexc_ticker is not None:
            ranked.append((
                min(
                    bitget_ticker.turnover_24h_usdt,
                    mexc_ticker.turnover_24h_usdt,
                ),
                pair,
            ))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if max_symbols == 0:
        selected = tuple(universe.common)
        selection_mode = "all_shared_qualifying_contracts"
    else:
        selected = tuple(pair for _, pair in ranked[:max_symbols])
        selection_mode = "explicit_diagnostic_top_n_by_weaker_venue_turnover"

    _write_universe_files(
        output_dir,
        bitget_contracts=bitget_contracts,
        mexc_contracts=mexc_contracts,
        mexc_country_contracts=mexc_country_contracts,
        universe=universe,
        selected=selected,
    )
    raw = Jsonl(output_dir / "raw_depth_events.jsonl")
    snapshots = Jsonl(output_dir / "depth_snapshots.jsonl")
    paired = Jsonl(output_dir / "paired_depth_observations.jsonl")
    state = DepthState(
        selected, raw, snapshots, paired, bitget_clock, mexc_clock,
        max_age_ms, max_skew_ms, observation_interval_ms,
    )

    # MEXC requires one full-depth subscription per contract; allow its
    # conservative 110ms subscription pacing to finish before ending capture.
    mexc_shards = tuple(
        selected[index:index + MEXC_MAX_SUBSCRIPTIONS_PER_CONNECTION]
        for index in range(0, len(selected), MEXC_MAX_SUBSCRIPTIONS_PER_CONNECTION)
    )
    mexc_warmup_seconds = max(
        (len(shard) * 0.11 for shard in mexc_shards), default=0.0
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration_seconds + mexc_warmup_seconds
    bitget_batches = _chunks([pair.bitget.symbol for pair in selected], 40)
    tasks = [
        asyncio.create_task(
            _run_bitget_batch(batch, state, deadline, index)
        )
        for index, batch in enumerate(bitget_batches, start=1)
    ]
    tasks.extend(
        asyncio.create_task(_run_mexc(shard, state, deadline, index))
        for index, shard in enumerate(mexc_shards, start=1)
    )

    tasks.append(asyncio.create_task(
        _run_periodic_sampler(state, deadline, observation_interval_ms)
    ))
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks),
            timeout=duration_seconds + mexc_warmup_seconds + 30,
        )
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
        "data_scope": (
            "full returned USDT-linear perpetual inventory on each venue; "
            "depth subscriptions only for the common intersection"
        ),
        "selection_mode": selection_mode,
        "bitget_exchange_contract_inventory_count": len(bitget_contracts),
        "mexc_exchange_contract_inventory_count": len(mexc_contracts),
        "mexc_country_contract_overlay_count": len(mexc_country_contracts),
        "mexc_global_catalog_symbols_not_returned_by_country_overlay_count": sum(
            spec.symbol not in {item.symbol for item in mexc_country_contracts}
            for spec in mexc_contracts
        ),
        "mexc_country_overlay_symbols_not_in_global_catalog_count": sum(
            spec.symbol not in {item.symbol for item in mexc_contracts}
            for spec in mexc_country_contracts
        ),
        "bitget_qualifying_usdt_linear_perpetual_count": sum(
            _qualifies(spec) for spec in bitget_contracts
        ),
        "mexc_qualifying_usdt_linear_perpetual_count": sum(
            _qualifies(spec) for spec in mexc_contracts
        ),
        "common_universe_count": len(universe.common),
        "unmatched_qualifying_bitget_count": len(universe.unmatched_bitget),
        "unmatched_qualifying_mexc_count": len(universe.unmatched_mexc),
        "ambiguous_common_identity_count": len(universe.ambiguous_keys),
        "selected_symbol_count": len(selected),
        "unselected_common_count": len(universe.common) - len(selected),
        "selected_symbols": [pair.base_asset for pair in selected],
        "bitget_connection_batch_count": len(bitget_batches),
        "mexc_subscriptions_requested": len(selected),
        "mexc_subscription_shard_count": len(mexc_shards),
        "mexc_max_subscriptions_per_connection": MEXC_MAX_SUBSCRIPTIONS_PER_CONNECTION,
        "mexc_subscription_warmup_seconds": round(mexc_warmup_seconds, 2),
        "screening_max_book_age_ms": max_age_ms,
        "screening_max_source_timestamp_skew_ms": max_skew_ms,
        "screening_observation_interval_ms": observation_interval_ms,
        **state.summary(),
        "execution_freshness_rule": (
            "screening tolerances do not authorize a simulated fill; "
            "execution must use a separately refreshed paired executable-book snapshot"
        ),
        "limitation": (
            "Full-depth snapshots only. No incremental book reconstruction, "
            "sequence continuity enforcement or simulated fills are implemented yet."
        ),
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "README.txt").write_text(
        "Public depth capture outputs\n"
        "============================\n"
        "venue_contract_inventory.csv: global returned venue contracts, qualification, overlay status and counterpart.\n"
        "mexc_country_contract_inventory.csv: separate country-aware MEXC catalog overlay.\n"
        "common_universe.csv: complete intersection of qualifying USDT-linear perpetuals.\n"
        "unmatched_and_ambiguous.csv: qualifying venue-only or ambiguous contracts.\n"
        "raw_depth_events.jsonl: raw public depth frames, subscription acknowledgements and errors.\n"
        "depth_snapshots.jsonl: parsed full-depth snapshots with native and normalized quantities.\n"
        "paired_depth_observations.jsonl: at-most-once-per-interval paired screening observations.\n"
        "summary.json: complete inventory, subscription, coverage and quality counts.\n\n"
        "Default selection captures every contract in common_universe.csv. Set --max-symbols only\n"
        "for an explicitly diagnostic top-N run. Screening freshness tolerances are 120 seconds\n"
        "for quote/book age and 60 seconds for cross-venue source timestamp skew. These are not\n"
        "execution fill tolerances. No trading credentials, private endpoints or orders are used.\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("depth-capture-output"))
    parser.add_argument("--duration-seconds", type=int, default=300)
    parser.add_argument(
        "--max-symbols",
        type=int,
        default=0,
        help="0 captures all shared qualifying contracts; positive values enable diagnostic top-N",
    )
    parser.add_argument("--max-quote-age-ms", type=int, default=120_000)
    parser.add_argument("--max-source-skew-ms", type=int, default=60_000)
    parser.add_argument("--observation-interval-seconds", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(
            run_depth_capture(
                args.output_dir,
                args.duration_seconds,
                args.max_symbols,
                args.max_quote_age_ms,
                args.max_source_skew_ms,
                args.observation_interval_seconds * 1000,
            )
        )
    except (PublicApiError, ValueError, OSError, TimeoutError) as exc:
        print(f"DEPTH_CAPTURE_FAILED: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
