"""Candidate-specific paired paper-entry authorization from current public evidence.

This module only builds an authorization object for the local paper ledger.
It has no exchange order, account, transfer, or private-API capability.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, replace
import json
import math
import statistics
from functools import lru_cache
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from .capital import (
    FORECAST_SCENARIO_NOTIONAL_USDT,
    PAPER_CAPITAL_USDT,
    PAPER_LEVERAGE,
    PAPER_MARGIN_PER_VENUE_USDT,
    PAIR_MARGIN_LOSS_LIMIT_PCT,
    PER_LEG_EMERGENCY_MARGIN_LOSS_LIMIT_PCT,
    TARGET_NOTIONAL_USDT,
)
from .execution import BookFill, simulate_sequential_pair_entry
from .models import BookLevel, Exchange, OrderBook, OrderSide
from .paper import PaperPosition
from .observation_quality import screen_research_observations
from .profitability import (
    AuthorizedPairEntry,
    ConvergenceForecast,
    ForecastScenario,
    ForecastValidationEvidence,
    FillCostInput,
    authorize_pair_entry,
)

D = Decimal
MAX_BOOK_AGE_MS = 15_000
MAX_PAIR_RECEIVE_SKEW_MS = 10_000
MIN_FUNDING_HISTORY = 8
MIN_SPREAD_CHANGES = 30
MINIMUM_NET_PROFIT_USDT = D("0.01")
PNL_RECONCILIATION_TOLERANCE_USDT = D("0.000000000000000001")
MAX_FORECAST_REPORT_AGE_MS = 60 * 60 * 1000
MAX_CANDIDATE_OBSERVATION_AGE_MS = 120_000


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def _load_inventory(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    result = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            result[(row["exchange"].lower(), row["symbol"])] = row
    return result


def _load_latest_books(path: Path) -> dict[tuple[str, str], OrderBook]:
    """Load a stable depth snapshot once per file version within a paper cycle."""
    stat = path.stat()
    return _load_latest_books_cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=8)
def _load_latest_books_cached(
    path_text: str, modified_ns: int, size_bytes: int
) -> dict[tuple[str, str], OrderBook]:
    # The mtime and size are part of the cache key so a later cycle or refresh
    # cannot reuse a stale book set after the JSONL file changes.
    del modified_ns, size_bytes
    return _load_latest_books_uncached(Path(path_text))


def _load_latest_books_uncached(path: Path) -> dict[tuple[str, str], OrderBook]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
                key = (str(row["exchange"]).lower(), str(row["symbol"]))
                if key not in latest or int(row["received_timestamp_ms"]) > int(latest[key]["received_timestamp_ms"]):
                    latest[key] = row
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
    books = {}
    for key, row in latest.items():
        try:
            books[key] = OrderBook(
                exchange=Exchange(key[0]),
                symbol=key[1],
                exchange_timestamp_ms=int(row["exchange_timestamp_ms"]),
                received_timestamp_ms=int(row["received_timestamp_ms"]),
                bids=tuple(BookLevel(D(str(x[0])), D(str(x[2]))) for x in row["bids"]),
                asks=tuple(BookLevel(D(str(x[0])), D(str(x[2]))) for x in row["asks"]),
            )
        except (ValueError, KeyError, TypeError, ArithmeticError):
            continue
    return books


def _walk_quantity(book: OrderBook, *, side: OrderSide, quantity_base: Decimal) -> BookFill:
    if quantity_base <= 0:
        raise ValueError("exit quantity must be positive")
    levels = book.asks if side is OrderSide.BUY else book.bids
    remaining = quantity_base
    notional = D("0")
    for level in levels:
        take = min(remaining, level.quantity_base)
        notional += take * level.price
        remaining -= take
        if remaining <= D("0.000000000001"):
            break
    if remaining > D("0.000000000001"):
        raise ValueError(f"insufficient executable depth to close {remaining} base units")
    return BookFill(
        side=side,
        quantity_base=quantity_base,
        notional_usdt=notional,
        average_price=notional / quantity_base,
        top_of_book_price=levels[0].price,
    )


def _validate_forecast_report(
    report: dict[str, Any],
    candidate: dict[str, Any],
    *,
    now_ms: int,
) -> None:
    if report.get("holdout_validated") is not True:
        raise ValueError("forecast report has no validated independent holdout")
    if report.get("status") != "validated_walk_forward_forecast":
        raise ValueError("forecast report status is not validated")
    report_hash = str(report.get("report_sha256", ""))
    if len(report_hash) != 64:
        raise ValueError("forecast report integrity hash is missing")
    hash_body = {
        key: value for key, value in report.items()
        if key not in {"report_sha256", "validated_at_ms"}
    }
    canonical = json.dumps(
        hash_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if hashlib.sha256(canonical).hexdigest() != report_hash:
        raise ValueError("forecast report integrity hash mismatch")
    validated_at = int(report.get("validated_at_ms", 0) or 0)
    holdout_end = int(report.get("holdout_end_ms", 0) or 0)
    if validated_at < holdout_end or validated_at > now_ms + 1_000:
        raise ValueError("forecast validation timestamp is inconsistent with holdout end")
    if now_ms - validated_at > MAX_FORECAST_REPORT_AGE_MS:
        raise ValueError("forecast validation report is stale")
    observed_at = int(candidate.get("latest_observed_at_ms", 0) or 0)
    if observed_at <= 0 or observed_at > now_ms + 1_000:
        raise ValueError("candidate feature timestamp is invalid")
    if now_ms - observed_at > MAX_CANDIDATE_OBSERVATION_AGE_MS:
        raise ValueError("candidate spread feature is stale")


def _read_clock_calibrations(summary: dict[str, Any]) -> tuple[int, int, int, int]:
    """Require explicit, finite current-run clock offsets and uncertainties."""
    calibrations = summary.get("clock_calibrations")
    if not isinstance(calibrations, dict):
        raise ValueError("blocked: explicit Bitget and MEXC clock calibrations are missing")

    values: dict[str, tuple[int, int]] = {}
    for venue in ("bitget", "mexc"):
        record = calibrations.get(venue)
        if not isinstance(record, dict):
            raise ValueError(f"blocked: explicit {venue} clock calibration is missing")
        offset = record.get("offset_ms")
        uncertainty = record.get("uncertainty_ms")
        if (
            isinstance(offset, bool)
            or not isinstance(offset, (int, float))
            or not math.isfinite(float(offset))
            or not float(offset).is_integer()
        ):
            raise ValueError(f"blocked: {venue} clock offset is missing or invalid")
        if (
            isinstance(uncertainty, bool)
            or not isinstance(uncertainty, (int, float))
            or not math.isfinite(float(uncertainty))
            or float(uncertainty) < 0
        ):
            raise ValueError(f"blocked: {venue} clock calibration uncertainty is missing or invalid")
        values[venue] = (int(offset), math.ceil(float(uncertainty)))

    return (
        values["bitget"][0],
        values["mexc"][0],
        values["bitget"][1],
        values["mexc"][1],
    )


def _validate_funding_reconciliation_inputs(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    bitget_symbol: str,
    mexc_symbol: str,
    now_ms: int,
) -> dict[str, dict[str, str]]:
    """Require funding records needed for later realized-PnL reconciliation.

    This validates data readiness only. It does not forecast or charge future
    funding to expected entry profitability.
    """
    readiness: dict[str, dict[str, str]] = {}
    for venue, symbol in (("bitget", bitget_symbol), ("mexc", mexc_symbol)):
        relevant = [
            row for row in rows
            if str(row.get("venue", "")).lower() == venue
            and str(row.get("symbol", "")) == symbol
            and str(row.get("base_asset", "")).upper() == asset.upper()
        ]
        current = [row for row in relevant if row.get("record_type") == "current_estimate"]
        if not current:
            raise ValueError(f"funding reconciliation metadata missing for {venue}:{symbol}")
        current_row = max(current, key=lambda row: int(row.get("captured_at_ms", 0) or 0))
        captured_at_ms = int(current_row.get("captured_at_ms", 0) or 0)
        if (
            captured_at_ms <= 0
            or captured_at_ms > now_ms + 1_000
            or now_ms - captured_at_ms > 15 * 60 * 1000
        ):
            raise ValueError(f"funding reconciliation metadata stale or invalid for {venue}:{symbol}")
        current_rate = D(str(current_row.get("funding_rate")))
        if not current_rate.is_finite():
            raise ValueError(f"current funding rate invalid for {venue}:{symbol}")

        historical = [
            row for row in relevant
            if row.get("source") == "public_historical_funding_endpoint"
            and row.get("settlement_timestamp_ms") is not None
            and int(row["settlement_timestamp_ms"]) <= now_ms
        ]
        deduplicated = {
            int(row["settlement_timestamp_ms"]): D(str(row["funding_rate"]))
            for row in historical
        }
        if len(deduplicated) < MIN_FUNDING_HISTORY:
            raise ValueError(
                f"funding reconciliation history incomplete for {venue}:{symbol}; "
                f"{len(deduplicated)} unique settlements, {MIN_FUNDING_HISTORY} required"
            )
        if any(not rate.is_finite() for rate in deduplicated.values()):
            raise ValueError(f"historical funding rate invalid for {venue}:{symbol}")

        interval_raw = current_row.get("funding_interval_hours")
        if interval_raw in (None, ""):
            stamps = sorted(deduplicated)
            intervals = [
                (right - left) / 3_600_000
                for left, right in zip(stamps, stamps[1:])
                if right > left
            ]
            interval_hours = statistics.median(intervals) if intervals else None
        else:
            interval_hours = float(interval_raw)
        if (
            interval_hours is None
            or not math.isfinite(float(interval_hours))
            or interval_hours <= 0
        ):
            raise ValueError(f"funding settlement interval unavailable for {venue}:{symbol}")

        readiness[venue] = {
            "historical_settlements": str(len(deduplicated)),
            "funding_interval_hours": str(interval_hours),
            "current_capture_age_ms": str(max(0, now_ms - captured_at_ms)),
        }
    return readiness


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        raise ValueError("cannot calculate a percentile from an empty sample")
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _funding_forecast(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    bitget_symbol: str,
    mexc_symbol: str,
    rich_venue: str,
    notionals_by_venue_usdt: dict[str, Decimal],
    horizon_hours: int,
    now_ms: int,
) -> tuple[Decimal, dict[str, Any]]:
    """Estimate signed cash flow only for the next settlement's published rate.

    Positive funding pays shorts and charges longs; negative funding reverses
    those flows. Current rates are applied only when exchange timestamp
    semantics establish that the captured rate remains applicable at the next
    settlement. Later settlements are reported as unpriced, never extrapolated
    from historical medians or assigned a default-negative cash flow.
    """
    if now_ms <= 0 or horizon_hours <= 0:
        raise ValueError("funding forecast clock and horizon must be positive")
    if rich_venue not in {"bitget", "mexc"}:
        raise ValueError("funding forecast rich venue is invalid")
    if set(notionals_by_venue_usdt) != {"bitget", "mexc"}:
        raise ValueError("funding forecast requires notional for each venue")
    horizon_end_ms = now_ms + horizon_hours * 3_600_000
    total_cash_flow = D("0")
    estimates: dict[str, Any] = {}

    for venue, symbol in (("bitget", bitget_symbol), ("mexc", mexc_symbol)):
        relevant = [
            row for row in rows
            if str(row.get("venue", "")).lower() == venue
            and str(row.get("symbol", "")) == symbol
            and str(row.get("base_asset", "")).upper() == asset.upper()
        ]
        current_rows = [
            row for row in relevant if row.get("record_type") == "current_estimate"
        ]
        if not current_rows:
            raise ValueError(f"current funding estimate missing for {venue}:{symbol}")
        current_row = max(
            current_rows, key=lambda row: int(row.get("captured_at_ms", 0) or 0)
        )
        captured_at_ms = int(current_row.get("captured_at_ms", 0) or 0)
        if (
            captured_at_ms <= 0
            or captured_at_ms > now_ms + 1_000
            or now_ms - captured_at_ms > 15 * 60 * 1000
        ):
            raise ValueError(f"current funding estimate stale or invalid for {venue}:{symbol}")
        current_rate = D(str(current_row.get("funding_rate")))
        if not current_rate.is_finite():
            raise ValueError(f"current funding rate is non-finite for {venue}:{symbol}")

        historical = [
            row for row in relevant
            if row.get("source") == "public_historical_funding_endpoint"
            and row.get("settlement_timestamp_ms") is not None
            and int(row["settlement_timestamp_ms"]) <= captured_at_ms
        ]
        deduplicated = {
            int(row["settlement_timestamp_ms"]): D(str(row["funding_rate"]))
            for row in historical
        }
        if len(deduplicated) < MIN_FUNDING_HISTORY:
            raise ValueError(f"funding history incomplete for {venue}:{symbol}")
        if any(not rate.is_finite() for rate in deduplicated.values()):
            raise ValueError(f"historical funding contains non-finite rates for {venue}:{symbol}")

        interval_raw = current_row.get("funding_interval_hours")
        if interval_raw in (None, ""):
            stamps = sorted(deduplicated)
            intervals = [
                (right - left) / 3_600_000
                for left, right in zip(stamps, stamps[1:])
                if right > left
            ]
            interval_hours = statistics.median(intervals) if intervals else None
        else:
            interval_hours = float(interval_raw)
        if (
            interval_hours is None
            or not math.isfinite(float(interval_hours))
            or interval_hours <= 0
        ):
            raise ValueError(f"funding settlement interval invalid for {venue}:{symbol}")
        interval_ms = int(float(interval_hours) * 3_600_000)
        if interval_ms <= 0:
            raise ValueError(f"funding settlement interval invalid for {venue}:{symbol}")

        reference_kind = str(current_row.get("funding_time_reference_kind") or "unknown")
        reference_ms = int(current_row.get("funding_time_reference_ms", 0) or 0)
        current_rate_applies = False
        if reference_kind == "next_settlement":
            if reference_ms <= 0:
                raise ValueError(f"next settlement timestamp missing for {venue}:{symbol}")
            first_settlement = reference_ms
            while first_settlement <= now_ms:
                first_settlement += interval_ms
            current_rate_applies = reference_ms > now_ms
        else:
            # Bitget exposes nextUpdate, not a direct settlement timestamp.
            # Anchor the next settlement on observed historical settlement times.
            first_settlement = max(deduplicated) + interval_ms
            while first_settlement <= now_ms:
                first_settlement += interval_ms
            current_rate_applies = (
                reference_kind == "next_rate_update"
                and reference_ms > first_settlement
            )

        settlements = []
        settlement = first_settlement
        while settlement <= horizon_end_ms:
            settlements.append(settlement)
            settlement += interval_ms

        priced = bool(settlements and current_rate_applies)
        signed_rate_flow = D("0")
        signed_contribution = D("0")
        if priced:
            signed_rate_flow = current_rate * (
                D("1") if venue == rich_venue else D("-1")
            )
            signed_contribution = (
                notionals_by_venue_usdt[venue] * signed_rate_flow
            )
            total_cash_flow += signed_contribution

        estimates[venue] = {
            "symbol": symbol,
            "funding_interval_hours": str(interval_hours),
            "current_funding_rate": str(current_rate),
            "current_rate_capture_age_ms": max(0, now_ms - captured_at_ms),
            "funding_time_reference_kind": reference_kind,
            "funding_time_reference_ms": reference_ms or None,
            "first_scheduled_settlement_ms": first_settlement,
            "settlement_count_in_horizon": len(settlements),
            "priced_settlement_count": 1 if priced else 0,
            "unpriced_settlement_count": len(settlements) - (1 if priced else 0),
            "current_rate_applied": priced,
            "signed_position_direction": "short" if venue == rich_venue else "long",
            "position_notional_usdt": str(notionals_by_venue_usdt[venue]),
            "estimated_signed_funding_cash_flow_usdt": str(signed_contribution),
            "unpriced_future_settlements_are_not_extrapolated": True,
        }

    return total_cash_flow, estimates


def _execution_delay_cost(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    notional_usdt: Decimal,
) -> tuple[Decimal, dict[str, Any]]:
    """Estimate a one-minute execution-delay cost from observed synchronized moves.

    This is an empirical P95 price-movement estimate over adjacent 30–90 second
    observations. It is not an exchange fee or a P99 legging/emergency reserve.
    """
    selected = []
    for row in rows:
        if str(row.get("base_asset", "")).upper() != asset.upper():
            continue
        try:
            selected.append((
                int(row["observed_at_ms"]),
                float(row["signed_spread_100_ln"]),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    selected.sort()
    spread_changes: list[float] = []
    for left, right in zip(selected, selected[1:]):
        elapsed_ms = right[0] - left[0]
        if 30_000 <= elapsed_ms <= 90_000:
            spread_changes.append(abs(right[1] - left[1]))

    raw_rows = [
        row for row in rows
        if str(row.get("base_asset", "")).upper() == asset.upper()
        and row.get("quality_pass") is True
    ]
    raw_rows.sort(key=lambda row: int(row.get("observed_at_ms", 0) or 0))
    bitget_returns: list[float] = []
    mexc_returns: list[float] = []
    for left, right in zip(raw_rows, raw_rows[1:]):
        try:
            elapsed_ms = int(right["observed_at_ms"]) - int(left["observed_at_ms"])
            if not 30_000 <= elapsed_ms <= 90_000:
                continue
            b0, b1 = float(left["bitget_mid"]), float(right["bitget_mid"])
            m0, m1 = float(left["mexc_mid"]), float(right["mexc_mid"])
            if min(b0, b1, m0, m1) <= 0:
                continue
            bitget_returns.append(abs(math.log(b1 / b0) * 100))
            mexc_returns.append(abs(math.log(m1 / m0) * 100))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue

    valid = min(len(spread_changes), len(bitget_returns), len(mexc_returns))
    if valid < MIN_SPREAD_CHANGES:
        raise ValueError(
            f"only {valid} synchronized 30–90 second spread/leg observations; "
            f"{MIN_SPREAD_CHANGES} required to estimate execution delay"
        )
    p95_spread = _percentile(spread_changes, 0.95)
    p95_bitget = _percentile(bitget_returns, 0.95)
    p95_mexc = _percentile(mexc_returns, 0.95)
    total_delay_pct_points = p95_spread + p95_bitget + p95_mexc
    delay_cost = notional_usdt * D(str(total_delay_pct_points)) / D("100")
    return delay_cost, {
        "observation_count": valid,
        "sampling_interval_ms": "30000–90000",
        "percentile": "95th",
        "p95_abs_spread_change_pct_points": str(p95_spread),
        "p95_bitget_abs_return_pct_points": str(p95_bitget),
        "p95_mexc_abs_return_pct_points": str(p95_mexc),
        "estimated_delay_movement_pct_points": str(total_delay_pct_points),
        "notional_usdt": str(notional_usdt),
        "execution_delay_cost_usdt": str(delay_cost),
    }


def build_candidate_authorization(
    *,
    asset: str,
    candidate_forecast: dict[str, Any],
    forecast_report: dict[str, Any],
    depth_dir: Path,
    funding_observations_path: Path,
    research_observations_path: Path,
    now_ms: int,
    venue_balances_usdt: dict[str, Decimal] | None = None,
    target_notional_usdt: Decimal = TARGET_NOTIONAL_USDT,
) -> tuple[AuthorizedPairEntry, dict[str, Any]]:
    """Build a complete, auditable authorization or raise with a specific blocker."""
    if candidate_forecast.get("holdout_validated") is not True:
        raise ValueError("candidate walk-forward forecast is not validated")
    _validate_forecast_report(forecast_report, candidate_forecast, now_ms=now_ms)
    target_notional_usdt = D(str(target_notional_usdt))
    if not target_notional_usdt.is_finite() or target_notional_usdt <= 0:
        raise ValueError("target notional must be a finite positive amount")
    if target_notional_usdt > PAPER_MARGIN_PER_VENUE_USDT * PAPER_LEVERAGE:
        raise ValueError(
            "target notional exceeds the "
            f"{PAPER_MARGIN_PER_VENUE_USDT}-per-venue, "
            f"{PAPER_LEVERAGE}x paper margin allocation"
        )

    inventory = _load_inventory(depth_dir / "venue_contract_inventory.csv")
    balances = {
        venue: D(str((venue_balances_usdt or {}).get(
            venue, PAPER_CAPITAL_USDT / D("2")
        )))
        for venue in ("bitget", "mexc")
    }
    common = {}
    with (depth_dir / "common_universe.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["base_asset"].upper() == asset.upper():
                common = row
                break
    if not common:
        raise ValueError("candidate is not in the current common USDT-perpetual universe")
    bitget_symbol, mexc_symbol = common["bitget_symbol"], common["mexc_symbol"]
    books = _load_latest_books(depth_dir / "depth_snapshots.jsonl")
    bitget_book = books.get(("bitget", bitget_symbol))
    mexc_book = books.get(("mexc", mexc_symbol))
    if bitget_book is None or mexc_book is None:
        raise ValueError("fresh paired executable depth is missing")
    for label, book in (("Bitget", bitget_book), ("MEXC", mexc_book)):
        book.validate(max_age_ms=MAX_BOOK_AGE_MS)
        age = now_ms - book.received_timestamp_ms
        if age < -1_000 or age > MAX_BOOK_AGE_MS:
            raise ValueError(f"{label} executable book receipt age {age}ms is outside tolerance")
    receive_skew = abs(bitget_book.received_timestamp_ms - mexc_book.received_timestamp_ms)
    if receive_skew > MAX_PAIR_RECEIVE_SKEW_MS:
        raise ValueError(f"paired executable book receive skew {receive_skew}ms exceeds tolerance")

    funding_rows = _read_jsonl(funding_observations_path)
    funding_reconciliation_readiness = _validate_funding_reconciliation_inputs(
        funding_rows,
        asset=asset,
        bitget_symbol=bitget_symbol,
        mexc_symbol=mexc_symbol,
        now_ms=now_ms,
    )
    research_rows, research_quality_rejections = screen_research_observations(
        _read_jsonl(research_observations_path)
    )
    asset_research_rows = [
        row for row in research_rows
        if str(row.get("base_asset", "")).upper() == asset.upper()
    ]
    if not asset_research_rows:
        raise ValueError("no research-grade spread observations remain for candidate")
    latest_research = max(asset_research_rows, key=lambda row: int(row["observed_at_ms"]))
    candidate_stamp = int(candidate_forecast["latest_observed_at_ms"])
    if int(latest_research["observed_at_ms"]) != candidate_stamp:
        raise ValueError("forecast feature does not match the latest screened research observation")
    candidate_spread = D(str(candidate_forecast["latest_signed_spread_100_ln"]))
    current_spread = D("100") * (bitget_book.mid_price / mexc_book.mid_price).ln()
    rich_venue = str(candidate_forecast.get("rich_venue", "")).lower()
    current_rich_venue = "bitget" if current_spread > 0 else "mexc" if current_spread < 0 else ""
    if not rich_venue or current_rich_venue != rich_venue:
        raise ValueError("current executable books disagree with the forecast rich-venue direction")
    if candidate_spread == 0:
        raise ValueError("candidate forecast spread is zero")
    spread_scale_ratio = abs(current_spread / candidate_spread)
    if spread_scale_ratio < D("0.5") or spread_scale_ratio > D("2"):
        raise ValueError("current executable spread magnitude is outside the forecast feature tolerance")
    rich_symbol = bitget_symbol if rich_venue == "bitget" else mexc_symbol
    cheap_venue = "mexc" if rich_venue == "bitget" else "bitget"
    cheap_symbol = mexc_symbol if rich_venue == "bitget" else bitget_symbol
    rich_inventory = inventory[(rich_venue, rich_symbol)]
    cheap_inventory = inventory[(cheap_venue, cheap_symbol)]
    rich_fee = D(rich_inventory["taker_fee_rate"])
    cheap_fee = D(cheap_inventory["taker_fee_rate"])
    max_notional_by_venue = {
        rich_venue: min(
            PAPER_MARGIN_PER_VENUE_USDT * PAPER_LEVERAGE,
            balances[rich_venue] / (D("1") / PAPER_LEVERAGE + rich_fee),
        ),
        cheap_venue: min(
            PAPER_MARGIN_PER_VENUE_USDT * PAPER_LEVERAGE,
            balances[cheap_venue] / (D("1") / PAPER_LEVERAGE + cheap_fee),
        ),
    }
    effective_target_notional = min(
        target_notional_usdt, *max_notional_by_venue.values()
    ).quantize(D("0.01"), rounding=ROUND_DOWN)
    if effective_target_notional <= 0:
        raise ValueError("venue balances cannot cover paired margin and entry fees")
    def round_fill_to_exchange_step(
        fill: BookFill,
        row: dict[str, str],
        label: str,
        book: OrderBook,
    ) -> BookFill:
        contract_size = D(row["contract_size_base"])
        qty_step = D(row["qty_step_native"])
        if contract_size <= 0 or qty_step <= 0:
            raise ValueError(f"{label} contract size or quantity step is invalid")
        native_qty = fill.quantity_base / contract_size
        rounded_native = (
            (native_qty / qty_step).to_integral_value(rounding=ROUND_DOWN) * qty_step
        )
        rounded_base = rounded_native * contract_size
        if rounded_base <= 0:
            raise ValueError(f"{label} leg rounds below zero at exchange quantity precision")

        # Reprice the exact rounded quantity against the captured book. Scaling
        # the pre-rounding VWAP is not reliable when the removed quantity came
        # from a deeper price level.
        rounded = _walk_quantity(book, side=fill.side, quantity_base=rounded_base)
        minimum_base = D(row["min_order_qty_native"]) * contract_size
        if rounded.quantity_base < minimum_base:
            raise ValueError(f"{label} leg is below exchange minimum base quantity")
        minimum_notional = row.get("min_notional_usdt", "")
        if minimum_notional and rounded.notional_usdt < D(minimum_notional):
            raise ValueError(f"{label} leg is below exchange minimum notional")
        return rounded

    rich_execution_book, cheap_execution_book = (
        (bitget_book, mexc_book) if rich_venue == "bitget" else (mexc_book, bitget_book)
    )
    minimum_affordable_target = max(
        D(rich_inventory.get("min_notional_usdt", "0") or "0"),
        D(cheap_inventory.get("min_notional_usdt", "0") or "0"),
        D("0.01"),
    )
    max_affordable_target = min(
        target_notional_usdt, *max_notional_by_venue.values()
    ).quantize(D("0.01"), rounding=ROUND_DOWN)
    if max_affordable_target <= 0:
        raise ValueError("venue balances cannot cover paired margin and entry fees")
    # Search all the way down to the exchange-derived minimum executable
    # notional. Precision balancing can legitimately discard more than 10%
    # of the paper balance cap on coarse quantity grids; unused paper margin
    # is preferable to a materially unmatched pair.
    search_floor = minimum_affordable_target
    trial_target = max_affordable_target
    search_attempts = 0
    last_search_error = "no_quantity_grid_candidate_evaluated"
    selected_pair = None
    while trial_target >= search_floor:
        search_attempts += 1
        trial = simulate_sequential_pair_entry(
            rich_venue=rich_venue,
            bitget_book=bitget_book,
            mexc_book=mexc_book,
            target_notional_per_leg_usdt=trial_target,
            second_leg_depth_haircut=D("0.25"),
        )
        if not trial.complete or trial.pair_entry is None:
            last_search_error = str(trial.reason)
        else:
            try:
                rounded_rich = round_fill_to_exchange_step(
                    trial.pair_entry.rich_fill, rich_inventory, "rich",
                    rich_execution_book,
                )
                rounded_cheap = round_fill_to_exchange_step(
                    trial.pair_entry.cheap_fill, cheap_inventory, "cheap",
                    cheap_execution_book,
                )

                # Quantity-step rounding is venue-specific. If it leaves one
                # leg larger, cap that leg to the smaller leg's executable
                # notional, then round DOWN again on the larger venue's own
                # native quantity grid. Never round UP or enlarge the smaller
                # leg merely to satisfy a balance threshold.
                rich_was_capped = rounded_rich.notional_usdt > rounded_cheap.notional_usdt
                cheap_was_capped = rounded_cheap.notional_usdt > rounded_rich.notional_usdt
                if rich_was_capped:
                    cap_scale = rounded_cheap.notional_usdt / rounded_rich.notional_usdt
                    capped_rich = BookFill(
                        side=rounded_rich.side,
                        quantity_base=rounded_rich.quantity_base * cap_scale,
                        notional_usdt=rounded_cheap.notional_usdt,
                        average_price=rounded_rich.average_price,
                        top_of_book_price=rounded_rich.top_of_book_price,
                    )
                    rounded_rich = round_fill_to_exchange_step(
                        capped_rich, rich_inventory, "rich_capped_to_cheap_capacity",
                        rich_execution_book,
                    )
                elif cheap_was_capped:
                    cap_scale = rounded_rich.notional_usdt / rounded_cheap.notional_usdt
                    capped_cheap = BookFill(
                        side=rounded_cheap.side,
                        quantity_base=rounded_cheap.quantity_base * cap_scale,
                        notional_usdt=rounded_rich.notional_usdt,
                        average_price=rounded_cheap.average_price,
                        top_of_book_price=rounded_cheap.top_of_book_price,
                    )
                    rounded_cheap = round_fill_to_exchange_step(
                        capped_cheap, cheap_inventory, "cheap_capped_to_rich_capacity",
                        cheap_execution_book,
                    )
                notional_gap = abs(
                    rounded_rich.notional_usdt - rounded_cheap.notional_usdt
                )
                paired_notional = min(
                    rounded_rich.notional_usdt, rounded_cheap.notional_usdt
                )
                if (
                    paired_notional >= minimum_affordable_target
                    and notional_gap <= paired_notional * D("0.01")
                ):
                    selected_pair = (
                        trial,
                        replace(
                            trial.pair_entry,
                            rich_fill=rounded_rich,
                            cheap_fill=rounded_cheap,
                        ),
                        trial_target,
                        paired_notional,
                        notional_gap,
                    )
                    break
                last_search_error = (
                    f"rounded rich={rounded_rich.notional_usdt} "
                    f"cheap={rounded_cheap.notional_usdt} "
                    f"gap={notional_gap} target={trial_target}"
                )
            except ValueError as exc:
                last_search_error = str(exc)
        trial_target = (trial_target - D("0.01")).quantize(
            D("0.01"), rounding=ROUND_DOWN
        )
    if selected_pair is None:
        raise ValueError(
            "no balanced executable pair above exchange-derived minimum capacity; "
            f"last precision/depth result: {last_search_error}"
        )
    sequential, pair_entry, grid_search_target, effective_target_notional, notional_gap = selected_pair
    emergency_stress = simulate_sequential_pair_entry(
        rich_venue=rich_venue,
        bitget_book=bitget_book,
        mexc_book=mexc_book,
        target_notional_per_leg_usdt=effective_target_notional,
        second_leg_depth_haircut=D("0.75"),
    )
    if not emergency_stress.complete and emergency_stress.residual_unhedged_notional_usdt != 0:
        raise ValueError("emergency partial-fill replay leaves residual unhedged notional")

    rich_book, cheap_book = (
        (bitget_book, mexc_book) if rich_venue == "bitget" else (mexc_book, bitget_book)
    )
    rich_exit = _walk_quantity(rich_book, side=OrderSide.BUY, quantity_base=pair_entry.rich_fill.quantity_base)
    cheap_exit = _walk_quantity(cheap_book, side=OrderSide.SELL, quantity_base=pair_entry.cheap_fill.quantity_base)
    entry_fills = (
        FillCostInput(pair_entry.rich_fill, rich_book.mid_price, rich_fee),
        FillCostInput(pair_entry.cheap_fill, cheap_book.mid_price, cheap_fee),
    )
    exit_fills = (
        FillCostInput(rich_exit, rich_book.mid_price, rich_fee),
        FillCostInput(cheap_exit, cheap_book.mid_price, cheap_fee),
    )

    horizon_hours = int(candidate_forecast["horizon_hours"])
    notionals_by_venue = {
        rich_venue: pair_entry.rich_fill.notional_usdt,
        cheap_venue: pair_entry.cheap_fill.notional_usdt,
    }
    funding_cash_flow, funding_details = _funding_forecast(
        funding_rows,
        asset=asset,
        bitget_symbol=bitget_symbol,
        mexc_symbol=mexc_symbol,
        rich_venue=rich_venue,
        notionals_by_venue_usdt=notionals_by_venue,
        horizon_hours=horizon_hours,
        now_ms=now_ms,
    )
    execution_delay_cost, execution_delay_details = _execution_delay_cost(
        research_rows,
        asset=asset,
        notional_usdt=effective_target_notional,
    )

    scenario_values = candidate_forecast.get("scenarios")
    if not isinstance(scenario_values, list):
        raise ValueError("candidate forecast scenarios are missing")
    scenarios = tuple(
        ForecastScenario(
            name=str(row["name"]),
            probability=D(str(row["probability"])),
            gross_pnl_usdt=(
                D(str(row["gross_pnl_per_10_usdt_leg"]))
                * effective_target_notional / FORECAST_SCENARIO_NOTIONAL_USDT
            ),
        )
        for row in scenario_values
    )
    cutoff = int(forecast_report["training_cutoff_ms"])
    holdout_start = int(forecast_report["holdout_start_ms"])
    holdout_end = int(forecast_report["holdout_end_ms"])
    validated_at = int(forecast_report["validated_at_ms"])
    holdout_count = int(forecast_report["holdout_independent_block_count"])
    calibration_error = D(str(forecast_report["holdout_calibration_error"]))
    evidence = ForecastValidationEvidence(
        holdout_id=f"{horizon_hours}h:{holdout_start}:{holdout_end}",
        report_sha256=str(forecast_report["report_sha256"]),
        training_data_end_ms=cutoff - 1,
        holdout_start_ms=holdout_start,
        holdout_end_ms=holdout_end,
        validated_at_ms=validated_at,
        holdout_observation_count=holdout_count,
        probability_calibration_error=calibration_error,
        maximum_calibration_error=D("0.10"),
    )
    forecast = ConvergenceForecast(
        horizon=f"{horizon_hours}h" if horizon_hours in (1, 4, 12, 24) else "24h",
        model_id=str(candidate_forecast["model_id"]),
        holdout_id=evidence.holdout_id,
        out_of_sample_validated=True,
        calibration_observation_count=holdout_count,
        validation_evidence=evidence,
        scenarios=scenarios,
    )

    summary = json.loads((depth_dir / "summary.json").read_text(encoding="utf-8"))
    (
        bitget_offset,
        mexc_offset,
        bitget_uncertainty,
        mexc_uncertainty,
    ) = _read_clock_calibrations(summary)
    authorization = authorize_pair_entry(
        pair_entry=pair_entry,
        bitget_book=bitget_book,
        mexc_book=mexc_book,
        entry_fills=entry_fills,
        exit_fills=exit_fills,
        execution_delay_cost_usdt=execution_delay_cost,
        funding_cash_flow_usdt=funding_cash_flow,
        now_ms=now_ms,
        bitget_clock_offset_ms=bitget_offset,
        mexc_clock_offset_ms=mexc_offset,
        bitget_clock_uncertainty_ms=bitget_uncertainty,
        mexc_clock_uncertainty_ms=mexc_uncertainty,
        forecast=forecast,
        minimum_net_profit_usdt=MINIMUM_NET_PROFIT_USDT,
    )
    diagnostics = {
        "base_asset": asset.upper(),
        "rich_venue": rich_venue,
        "requested_target_notional_per_leg_usdt": str(target_notional_usdt),
        "target_notional_per_leg_usdt": str(effective_target_notional),
        "venue_balances_usdt": {venue: str(value) for venue, value in balances.items()},
        "venue_fee_rates": {rich_venue: str(rich_fee), cheap_venue: str(cheap_fee)},
        "maximum_fee_and_margin_funded_notional_by_venue_usdt": {
            venue: str(value) for venue, value in max_notional_by_venue.items()
        },
        "balance_limited_sizing": max_affordable_target < target_notional_usdt,
        "precision_limited_sizing": effective_target_notional < max_affordable_target,
        "quantity_grid_search": {
            "attempts": search_attempts,
            "balance_capped_target_notional_usdt": str(max_affordable_target),
            "minimum_executable_target_notional_usdt": str(minimum_affordable_target),
            "selected_trial_target_notional_usdt": str(grid_search_target),
            "paired_executable_notional_usdt": str(effective_target_notional),
            "notional_gap_usdt": str(notional_gap),
            "size_utilization_of_balance_cap": str(
                effective_target_notional / max_affordable_target
            ),
        },
        "expected_gross_pnl_usdt": str(authorization.decision.expected_gross_pnl_usdt),
        "net_frictions_usdt": str(authorization.decision.net_frictions_usdt),
        "expected_net_pnl_usdt": str(authorization.decision.expected_net_pnl_usdt),
        "approved": authorization.decision.approved,
        "funding_reconciliation_readiness": funding_reconciliation_readiness,
        "funding_forecast": funding_details,
        "funding_cash_flow_usdt": str(authorization.frictions.funding_cash_flow_usdt),
        "execution_delay_estimate": execution_delay_details,
        "deterministic_costs_usdt": {
            "entry_fees": str(authorization.frictions.entry_fees_usdt),
            "exit_fees": str(authorization.frictions.exit_fees_usdt),
            "entry_slippage": str(authorization.frictions.entry_slippage_usdt),
            "exit_slippage": str(authorization.frictions.exit_slippage_usdt),
            "execution_delay": str(authorization.frictions.execution_delay_cost_usdt),
            "gross_expenses_before_funding": str(authorization.frictions.deterministic_costs_usdt),
            "signed_funding_cash_flow": str(authorization.frictions.funding_cash_flow_usdt),
            "net_frictions_after_funding": str(authorization.frictions.net_frictions_usdt),
        },
        "excluded_from_expected_profitability_costs": [
            "unpriced future funding settlements beyond the next currently published rate",
            "P99 legging-risk reserve",
            "stress-scenario emergency-unwind reserve",
            "assumed capital-lockup APR",
            "model-uncertainty reserve",
        ],
        "paper_margin_per_venue_usdt": str(PAPER_MARGIN_PER_VENUE_USDT),
        "paper_leverage_per_leg": str(PAPER_LEVERAGE),
        "pre_funded_both_venues_assumption": True,
        "minimum_net_profit_usdt": str(MINIMUM_NET_PROFIT_USDT),
        "sequential_execution_stress": {
            "entry_second_leg_depth_haircut": "0.25",
            "emergency_second_leg_depth_haircut": "0.75",
            "entry_replay_complete": sequential.complete,
            "emergency_replay_complete": emergency_stress.complete,
            "emergency_unwind_cost_is_not_charged_as_expected_cost": True,
            "residual_unhedged_notional_usdt": str(emergency_stress.residual_unhedged_notional_usdt),
        },
    }
    return authorization, diagnostics


@dataclass(frozen=True, slots=True)
class ExitPlan:
    should_exit: bool
    reason: str
    bitget_book: OrderBook
    mexc_book: OrderBook
    bitget_clock_offset_ms: int
    mexc_clock_offset_ms: int
    bitget_clock_uncertainty_ms: int
    mexc_clock_uncertainty_ms: int
    rich_exit: FillCostInput
    cheap_exit: FillCostInput
    funding_cash_flow_usdt: Decimal
    funding_cash_flow_by_venue_usdt: dict[str, Decimal]
    additional_costs_usdt: Decimal
    additional_costs_by_venue_usdt: dict[str, Decimal]
    current_abs_spread_pct_points: Decimal
    entry_abs_spread_pct_points: Decimal
    mark_to_market_pnl_usdt: Decimal
    net_mark_to_market_pnl_usdt: Decimal
    cumulative_net_costs_usdt: Decimal
    entry_execution_delay_cost_usdt: Decimal
    rich_leg_mark_to_market_pnl_usdt: Decimal
    cheap_leg_mark_to_market_pnl_usdt: Decimal
    rich_leg_net_mark_to_market_pnl_usdt: Decimal
    cheap_leg_net_mark_to_market_pnl_usdt: Decimal
    venue_pnl_rounding_adjustment_usdt: Decimal
    rich_leg_margin_used_usdt: Decimal
    cheap_leg_margin_used_usdt: Decimal
    combined_margin_used_usdt: Decimal
    pair_margin_loss_limit_pct: Decimal
    pair_loss_guard_usdt: Decimal
    per_leg_emergency_margin_loss_limit_pct: Decimal
    rich_leg_emergency_loss_guard_usdt: Decimal
    cheap_leg_emergency_loss_guard_usdt: Decimal
    switching_cost_usdt: Decimal
    remaining_horizon_hours: Decimal


def _margin_loss_guard_for_notional(
    entry_notional_usdt: Decimal,
    loss_limit_pct: Decimal,
) -> tuple[Decimal, Decimal]:
    """Return actual entry margin and its negative percentage loss threshold."""
    if not entry_notional_usdt.is_finite() or entry_notional_usdt <= 0:
        raise ValueError("entry notional must be finite and positive")
    if not PAPER_LEVERAGE.is_finite() or PAPER_LEVERAGE <= 0:
        raise ValueError("paper leverage must be finite and positive")
    if (
        not loss_limit_pct.is_finite()
        or loss_limit_pct <= 0
        or loss_limit_pct > 100
    ):
        raise ValueError("margin loss limit must be between 0 and 100 percent")
    margin_used = entry_notional_usdt / PAPER_LEVERAGE
    loss_guard = -(margin_used * loss_limit_pct / D("100"))
    return margin_used, loss_guard


def _allocate_pair_cost_by_notional(
    pair_cost_usdt: Decimal,
    rich_notional_usdt: Decimal,
    cheap_notional_usdt: Decimal,
) -> tuple[Decimal, Decimal]:
    """Allocate a pair-level cost pro rata to executed entry notionals."""
    total_notional = rich_notional_usdt + cheap_notional_usdt
    if (
        not pair_cost_usdt.is_finite()
        or pair_cost_usdt < 0
        or rich_notional_usdt <= 0
        or cheap_notional_usdt <= 0
        or total_notional <= 0
    ):
        raise ValueError("pair cost allocation inputs must be valid")
    rich_cost = pair_cost_usdt * rich_notional_usdt / total_notional
    return rich_cost, pair_cost_usdt - rich_cost


def _realized_funding_since_entry(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    bitget_symbol: str,
    mexc_symbol: str,
    position: PaperPosition,
    now_ms: int,
) -> tuple[Decimal, dict[str, Any]]:
    cash_by_venue: dict[str, Decimal] = {}
    detail: dict[str, Any] = {}
    for venue, symbol, entry_fill in (
        ("bitget", bitget_symbol, position.rich_entry_fill if position.rich_venue == "bitget" else position.cheap_entry_fill),
        ("mexc", mexc_symbol, position.rich_entry_fill if position.rich_venue == "mexc" else position.cheap_entry_fill),
    ):
        relevant = [
            row for row in rows
            if str(row.get("venue", "")).lower() == venue
            and str(row.get("symbol", "")) == symbol
            and str(row.get("base_asset", "")).upper() == asset.upper()
        ]
        current = [row for row in relevant if row.get("record_type") == "current_estimate"]
        historical = [
            row for row in relevant
            if row.get("source") == "public_historical_funding_endpoint"
            and row.get("settlement_timestamp_ms") is not None
        ]
        if not current or len(historical) < MIN_FUNDING_HISTORY:
            raise ValueError(f"cannot reconcile realized funding for {venue}:{symbol}")
        current_row = max(current, key=lambda x: int(x.get("captured_at_ms", 0) or 0))
        captured_at_ms = int(current_row.get("captured_at_ms", 0) or 0)
        if captured_at_ms <= 0 or captured_at_ms > now_ms + 1_000 or now_ms - captured_at_ms > 15 * 60 * 1000:
            raise ValueError(f"current funding interval metadata is stale or invalid for {venue}:{symbol}")
        historical.sort(key=lambda x: int(x["settlement_timestamp_ms"]))
        interval_raw = current_row.get("funding_interval_hours")
        if interval_raw in (None, ""):
            intervals = [
                (int(right["settlement_timestamp_ms"]) - int(left["settlement_timestamp_ms"])) / 3_600_000
                for left, right in zip(historical, historical[1:])
                if int(right["settlement_timestamp_ms"]) > int(left["settlement_timestamp_ms"])
            ]
            interval_hours = statistics.median(intervals) if intervals else None
        else:
            interval_hours = float(interval_raw)
        if interval_hours is None or not math.isfinite(float(interval_hours)) or interval_hours <= 0:
            raise ValueError(f"funding interval is unknown or invalid for {venue}:{symbol}")
        interval_ms = int(interval_hours * 3_600_000)
        before = [
            int(row["settlement_timestamp_ms"])
            for row in historical
            if int(row["settlement_timestamp_ms"]) <= position.entry_timestamp_ms
        ]
        if not before:
            raise ValueError(f"no pre-entry funding anchor for {venue}:{symbol}")
        expected = max(before) + interval_ms
        settled = {
            int(row["settlement_timestamp_ms"]): D(str(row["funding_rate"]))
            for row in historical
            if position.entry_timestamp_ms < int(row["settlement_timestamp_ms"]) <= now_ms
        }
        realized_rate_sum = D("0")
        count = 0
        while expected <= now_ms:
            matches = [
                (stamp, rate) for stamp, rate in settled.items()
                if abs(stamp - expected) <= 5 * 60 * 1000
            ]
            if not matches:
                raise ValueError(f"expected funding settlement missing for {venue}:{symbol} at {expected}")
            stamp, rate = min(matches, key=lambda item: abs(item[0] - expected))
            realized_rate_sum += rate
            count += 1
            expected = stamp + interval_ms
        notional = entry_fill.notional_usdt
        cash_by_venue[venue] = notional * realized_rate_sum
        detail[venue] = {
            "settlements_reconciled": count,
            "realized_rate_sum": str(realized_rate_sum),
            "cash_flow_usdt": str(
                cash_by_venue[venue]
                if venue == position.rich_venue
                else -cash_by_venue[venue]
            ),
            "funding_interval_hours": interval_hours,
        }

    # The rich leg is short (receives positive funding); the cheap leg is long.
    if position.rich_venue == "bitget":
        cash_flow = cash_by_venue["bitget"] - cash_by_venue["mexc"]
    else:
        cash_flow = cash_by_venue["mexc"] - cash_by_venue["bitget"]
    return cash_flow, detail


def build_exit_plan(
    *,
    position: PaperPosition,
    depth_dir: Path,
    funding_observations_path: Path,
    now_ms: int,
    convergence_exit_fraction: Decimal = D("0.50"),
    adverse_stop_fraction: Decimal = D("1.25"),
    maximum_holding_hours: int = 24,
) -> ExitPlan:
    """Build a fresh, funding-reconciled exit plan for an existing paper spread."""
    if position.rich_entry_fill is None or position.cheap_entry_fill is None:
        raise ValueError("open position is missing persisted entry fills")
    inventory = _load_inventory(depth_dir / "venue_contract_inventory.csv")
    common = {}
    with (depth_dir / "common_universe.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["base_asset"].upper() == position.symbol.upper():
                common = row
                break
    if not common:
        raise ValueError("open position is not in the current common contract universe")
    bitget_symbol, mexc_symbol = common["bitget_symbol"], common["mexc_symbol"]
    books = _load_latest_books(depth_dir / "depth_snapshots.jsonl")
    bitget_book, mexc_book = books.get(("bitget", bitget_symbol)), books.get(("mexc", mexc_symbol))
    if bitget_book is None or mexc_book is None:
        raise ValueError("fresh paired books unavailable for exit")
    for book in (bitget_book, mexc_book):
        book.validate(max_age_ms=MAX_BOOK_AGE_MS)
        age = now_ms - book.received_timestamp_ms
        if age < -1_000 or age > MAX_BOOK_AGE_MS:
            raise ValueError("exit book receipt age outside freshness tolerance")
    if abs(bitget_book.received_timestamp_ms - mexc_book.received_timestamp_ms) > MAX_PAIR_RECEIVE_SKEW_MS:
        raise ValueError("exit books exceed paired receive-skew tolerance")

    rich_book, cheap_book = (
        (bitget_book, mexc_book) if position.rich_venue == "bitget" else (mexc_book, bitget_book)
    )
    rich_fill = _walk_quantity(rich_book, side=OrderSide.BUY, quantity_base=position.rich_entry_fill.quantity_base)
    cheap_fill = _walk_quantity(cheap_book, side=OrderSide.SELL, quantity_base=position.cheap_entry_fill.quantity_base)
    rich_symbol = bitget_symbol if position.rich_venue == "bitget" else mexc_symbol
    cheap_venue = "mexc" if position.rich_venue == "bitget" else "bitget"
    cheap_symbol = mexc_symbol if position.rich_venue == "bitget" else bitget_symbol
    rich_fee = D(inventory[(position.rich_venue, rich_symbol)]["taker_fee_rate"])
    cheap_fee = D(inventory[(cheap_venue, cheap_symbol)]["taker_fee_rate"])
    rich_exit = FillCostInput(rich_fill, rich_book.mid_price, rich_fee)
    cheap_exit = FillCostInput(cheap_fill, cheap_book.mid_price, cheap_fee)

    entry_ratio = position.rich_entry_fill.average_price / position.cheap_entry_fill.average_price
    current_ratio = rich_book.mid_price / cheap_book.mid_price
    entry_abs = D(str(abs(math.log(float(entry_ratio)) * 100)))
    current_abs = D(str(abs(math.log(float(current_ratio)) * 100)))
    elapsed_ms = now_ms - position.entry_timestamp_ms
    reasons = []
    if entry_abs > 0 and current_abs <= entry_abs * convergence_exit_fraction:
        reasons.append("50_percent_basis_convergence_target")
    if entry_abs > 0 and current_abs >= entry_abs * adverse_stop_fraction:
        reasons.append("25_percent_adverse_basis_expansion_stop")
    if elapsed_ms >= maximum_holding_hours * 3_600_000:
        reasons.append("maximum_holding_horizon_reached")
    # Match the paper ledger's quantity-times-price P&L exactly. Using
    # quote-notional differences here can leave sub-cent Decimal rounding
    # residuals that break strict pair/venue reconciliation.
    rich_leg_mark_to_market = (
        position.rich_entry_fill.quantity_base
        * (position.rich_entry_fill.average_price - rich_fill.average_price)
    )
    cheap_leg_mark_to_market = (
        position.cheap_entry_fill.quantity_base
        * (cheap_fill.average_price - position.cheap_entry_fill.average_price)
    )
    rich_margin_used, rich_emergency_loss_guard = _margin_loss_guard_for_notional(
        position.rich_entry_fill.notional_usdt,
        PER_LEG_EMERGENCY_MARGIN_LOSS_LIMIT_PCT,
    )
    cheap_margin_used, cheap_emergency_loss_guard = _margin_loss_guard_for_notional(
        position.cheap_entry_fill.notional_usdt,
        PER_LEG_EMERGENCY_MARGIN_LOSS_LIMIT_PCT,
    )

    funding_rows = _read_jsonl(funding_observations_path)
    bitget_symbol_for_funding = bitget_symbol
    mexc_symbol_for_funding = mexc_symbol
    funding_cash, funding_detail = _realized_funding_since_entry(
        funding_rows,
        asset=position.symbol,
        bitget_symbol=bitget_symbol_for_funding,
        mexc_symbol=mexc_symbol_for_funding,
        position=position,
        now_ms=now_ms,
    )
    elapsed_hours = D(str(max(0, elapsed_ms) / 3_600_000))
    remaining_horizon_hours = max(
        D("0"), D(str(maximum_holding_hours)) - elapsed_hours
    )
    funding_cash_flow_by_venue = {
        venue: Decimal(str(funding_detail.get(venue, {}).get("cash_flow_usdt", "0")))
        for venue in ("bitget", "mexc")
    }
    # Settled funding is included at its observed settlement rate. No future
    # funding estimate, capital APR or stress reserve is booked as an expense.
    additional_costs_by_venue = {"bitget": D("0"), "mexc": D("0")}
    if sum(funding_cash_flow_by_venue.values(), Decimal("0")) != funding_cash:
        raise ValueError("funding_cash_flow_venue_reconciliation_failed")
    additional_costs = D("0")
    mark_to_market = rich_leg_mark_to_market + cheap_leg_mark_to_market
    rich_exit_fee = rich_fill.notional_usdt * rich_fee
    cheap_exit_fee = cheap_fill.notional_usdt * cheap_fee
    exit_fees = rich_exit_fee + cheap_exit_fee
    entry_delay_cost = position.entry_execution_delay_cost_usdt
    if not entry_delay_cost.is_finite() or entry_delay_cost < 0:
        raise ValueError("entry execution-delay cost must be finite and non-negative")

    # Ledger-created positions carry venue-level entry fees. Directly-created
    # legacy fixtures may contain only the pair total, in which case allocate
    # that total pro rata so the two venue marks still reconcile.
    rich_entry_fee = position.rich_entry_fee_usdt
    cheap_entry_fee = position.cheap_entry_fee_usdt
    if rich_entry_fee + cheap_entry_fee != position.entry_fees_usdt:
        rich_entry_fee, cheap_entry_fee = _allocate_pair_cost_by_notional(
            position.entry_fees_usdt,
            position.rich_entry_fill.notional_usdt,
            position.cheap_entry_fill.notional_usdt,
        )
    rich_delay_cost, cheap_delay_cost = _allocate_pair_cost_by_notional(
        entry_delay_cost,
        position.rich_entry_fill.notional_usdt,
        position.cheap_entry_fill.notional_usdt,
    )
    additional_costs_by_venue = {"bitget": D("0"), "mexc": D("0")}
    rich_additional_costs = additional_costs_by_venue[position.rich_venue]
    cheap_additional_costs = additional_costs_by_venue[cheap_venue]
    rich_net_pnl = (
        rich_leg_mark_to_market - rich_entry_fee - rich_exit_fee
        - rich_delay_cost - rich_additional_costs
        + funding_cash_flow_by_venue[position.rich_venue]
    )
    cheap_net_pnl = (
        cheap_leg_mark_to_market - cheap_entry_fee - cheap_exit_fee
        - cheap_delay_cost - cheap_additional_costs
        + funding_cash_flow_by_venue[cheap_venue]
    )
    cumulative_net_costs = (
        position.entry_fees_usdt + exit_fees + entry_delay_cost
        + additional_costs - funding_cash
    )
    net_mark_to_market = mark_to_market - cumulative_net_costs
    venue_sum = rich_net_pnl + cheap_net_pnl
    venue_pnl_rounding_adjustment = net_mark_to_market - venue_sum
    if abs(venue_pnl_rounding_adjustment) > PNL_RECONCILIATION_TOLERANCE_USDT:
        raise ValueError(
            "per_venue_net_mark_to_market_does_not_reconcile: "
            f"delta={venue_pnl_rounding_adjustment} exceeds "
            f"{PNL_RECONCILIATION_TOLERANCE_USDT} USDT tolerance"
        )
    # Decimal context rounding can leave an immaterial sub-atto-USDT
    # remainder when pair-level and venue-level costs are aggregated in a
    # different order. Allocate only that bounded residual to the cheap leg.
    cheap_net_pnl += venue_pnl_rounding_adjustment
    if rich_net_pnl + cheap_net_pnl != net_mark_to_market:
        raise ValueError("per_venue_net_mark_to_market_does_not_reconcile_after_rounding_adjustment")

    combined_margin_used = rich_margin_used + cheap_margin_used
    pair_loss_guard = -(
        combined_margin_used * PAIR_MARGIN_LOSS_LIMIT_PCT / D("100")
    )
    # The pair stop is primary: a hedge is evaluated on cumulative net P&L,
    # after fees, modeled entry delay and settled funding. Executed fill prices
    # already embed entry/exit slippage, so slippage is not deducted twice.
    if net_mark_to_market <= pair_loss_guard:
        reasons.append("cumulative_pair_net_loss_guard")
    # The venue guard is a separate catastrophic safeguard. It is intentionally
    # wider than the pair stop because the exchanges do not share collateral.
    if rich_net_pnl <= rich_emergency_loss_guard:
        reasons.append("rich_venue_emergency_margin_loss_guard")
    if cheap_net_pnl <= cheap_emergency_loss_guard:
        reasons.append("cheap_venue_emergency_margin_loss_guard")

    summary = json.loads((depth_dir / "summary.json").read_text(encoding="utf-8"))
    (
        bitget_offset,
        mexc_offset,
        bitget_uncertainty,
        mexc_uncertainty,
    ) = _read_clock_calibrations(summary)
    return ExitPlan(
        should_exit=bool(reasons),
        reason=";".join(reasons) if reasons else "hold_open_position",
        bitget_book=bitget_book,
        mexc_book=mexc_book,
        bitget_clock_offset_ms=bitget_offset,
        mexc_clock_offset_ms=mexc_offset,
        bitget_clock_uncertainty_ms=bitget_uncertainty,
        mexc_clock_uncertainty_ms=mexc_uncertainty,
        rich_exit=rich_exit,
        cheap_exit=cheap_exit,
        funding_cash_flow_usdt=funding_cash,
        funding_cash_flow_by_venue_usdt=funding_cash_flow_by_venue,
        additional_costs_usdt=additional_costs,
        additional_costs_by_venue_usdt=additional_costs_by_venue,
        current_abs_spread_pct_points=current_abs,
        entry_abs_spread_pct_points=entry_abs,
        mark_to_market_pnl_usdt=mark_to_market,
        net_mark_to_market_pnl_usdt=net_mark_to_market,
        cumulative_net_costs_usdt=cumulative_net_costs,
        entry_execution_delay_cost_usdt=entry_delay_cost,
        rich_leg_mark_to_market_pnl_usdt=rich_leg_mark_to_market,
        cheap_leg_mark_to_market_pnl_usdt=cheap_leg_mark_to_market,
        rich_leg_net_mark_to_market_pnl_usdt=rich_net_pnl,
        cheap_leg_net_mark_to_market_pnl_usdt=cheap_net_pnl,
        venue_pnl_rounding_adjustment_usdt=venue_pnl_rounding_adjustment,
        rich_leg_margin_used_usdt=rich_margin_used,
        cheap_leg_margin_used_usdt=cheap_margin_used,
        combined_margin_used_usdt=combined_margin_used,
        pair_margin_loss_limit_pct=PAIR_MARGIN_LOSS_LIMIT_PCT,
        pair_loss_guard_usdt=pair_loss_guard,
        per_leg_emergency_margin_loss_limit_pct=PER_LEG_EMERGENCY_MARGIN_LOSS_LIMIT_PCT,
        rich_leg_emergency_loss_guard_usdt=rich_emergency_loss_guard,
        cheap_leg_emergency_loss_guard_usdt=cheap_emergency_loss_guard,
        switching_cost_usdt=rich_exit.fill.notional_usdt * rich_fee
        + cheap_exit.fill.notional_usdt * cheap_fee,
        remaining_horizon_hours=remaining_horizon_hours,
    )
