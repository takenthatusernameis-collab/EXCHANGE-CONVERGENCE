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
    build_trade_friction,
    validate_pair_execution_books,
)

D = Decimal
MAX_BOOK_AGE_MS = 15_000
MAX_PAIR_RECEIVE_SKEW_MS = 10_000
MIN_FUNDING_HISTORY = 8
MIN_SPREAD_CHANGES = 30
CAPITAL_APR_ASSUMPTION = D("0.25")
MINIMUM_NET_PROFIT_USDT = D("0.01")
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


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        raise ValueError("percentile requires observations")
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return ordered[index]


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


def _funding_forecast(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    bitget_symbol: str,
    mexc_symbol: str,
    rich_venue: str,
    horizon_hours: int,
    notional_usdt: Decimal,
    now_ms: int,
) -> tuple[Decimal, Decimal, dict[str, Any]]:
    """Forecast scheduled funding cash flows without confusing update times with settlements."""
    if now_ms <= 0 or horizon_hours <= 0:
        raise ValueError("funding forecast clock and horizon must be positive")
    horizon_end_ms = now_ms + horizon_hours * 3_600_000
    estimates: dict[str, dict[str, Any]] = {}
    for venue, symbol in (("bitget", bitget_symbol), ("mexc", mexc_symbol)):
        relevant = [
            row for row in rows
            if str(row.get("venue", "")).lower() == venue
            and str(row.get("symbol", "")) == symbol
            and str(row.get("base_asset", "")).upper() == asset.upper()
        ]
        current = [row for row in relevant if row.get("record_type") == "current_estimate"]
        if not current:
            raise ValueError(f"current funding estimate missing for {venue}:{symbol}")
        current_row = max(current, key=lambda x: int(x.get("captured_at_ms", 0) or 0))
        captured_at_ms = int(current_row.get("captured_at_ms", 0) or 0)
        if captured_at_ms <= 0 or captured_at_ms > now_ms + 1_000:
            raise ValueError(f"current funding capture timestamp invalid for {venue}:{symbol}")
        if now_ms - captured_at_ms > 15 * 60 * 1000:
            raise ValueError(f"current funding estimate stale for {venue}:{symbol}")

        historical = [
            row for row in relevant
            if row.get("source") == "public_historical_funding_endpoint"
            and row.get("settlement_timestamp_ms") is not None
            and int(row["settlement_timestamp_ms"]) <= captured_at_ms
        ]
        if len(historical) < MIN_FUNDING_HISTORY:
            raise ValueError(f"funding history incomplete for {venue}:{symbol}")
        historical.sort(key=lambda x: int(x["settlement_timestamp_ms"]))
        deduplicated = {
            int(row["settlement_timestamp_ms"]): D(str(row["funding_rate"]))
            for row in historical
        }
        historical_rates = list(deduplicated.values())
        if len(historical_rates) < MIN_FUNDING_HISTORY:
            raise ValueError(f"unique funding history incomplete for {venue}:{symbol}")
        if any(not rate.is_finite() for rate in historical_rates):
            raise ValueError(f"non-finite funding rate in {venue}:{symbol}")

        interval_raw = current_row.get("funding_interval_hours")
        if interval_raw in (None, ""):
            intervals = [
                (right - left) / 3_600_000
                for left, right in zip(deduplicated, list(deduplicated)[1:])
                if right > left
            ]
            interval_hours = statistics.median(intervals) / 1 if intervals else None
        else:
            interval_hours = float(interval_raw)
        if interval_hours is None or not math.isfinite(float(interval_hours)) or interval_hours <= 0:
            raise ValueError(f"funding interval is unknown for {venue}:{symbol}")
        interval_ms = int(float(interval_hours) * 3_600_000)
        if interval_ms <= 0:
            raise ValueError(f"funding interval is invalid for {venue}:{symbol}")

        median_rate = D(str(statistics.median(historical_rates[-24:])))
        current_rate = D(str(current_row["funding_rate"]))
        if not current_rate.is_finite():
            raise ValueError(f"non-finite current funding rate in {venue}:{symbol}")
        deviations = [abs(float(rate - median_rate)) for rate in historical_rates[-24:]]
        rate_uncertainty = D(str(_percentile(deviations, 0.95)))
        last_settlement = max(deduplicated)
        first_predicted = last_settlement + interval_ms
        while first_predicted <= now_ms:
            first_predicted += interval_ms

        reference_kind = str(current_row.get("funding_time_reference_kind") or "unknown")
        reference_timestamp = int(current_row.get("funding_time_reference_ms", 0) or 0)
        if reference_kind == "next_settlement":
            if reference_timestamp <= 0:
                raise ValueError(f"next settlement timestamp missing for {venue}:{symbol}")
            first_settlement = reference_timestamp
            while first_settlement <= now_ms:
                first_settlement += interval_ms
        else:
            first_settlement = first_predicted

        settlement_times = []
        settlement = first_settlement
        while settlement <= horizon_end_ms:
            settlement_times.append(settlement)
            settlement += interval_ms

        use_current_rate = False
        if settlement_times and reference_timestamp > now_ms:
            if reference_kind == "next_settlement":
                use_current_rate = settlement_times[0] == reference_timestamp
            elif reference_kind == "next_rate_update":
                # The current rate is usable only if it cannot be updated before
                # the next scheduled settlement.
                use_current_rate = reference_timestamp > settlement_times[0]

        expected_rates = []
        for index, _ in enumerate(settlement_times):
            expected_rates.append(
                current_rate if index == 0 and use_current_rate else median_rate
            )
        expected_rate_sum = sum(expected_rates, D("0"))
        estimates[venue] = {
            "interval_hours": str(interval_hours),
            "settlements": len(settlement_times),
            "settlement_timestamps_ms": settlement_times,
            "current_rate": str(current_rate),
            "current_reference_kind": reference_kind,
            "current_reference_timestamp_ms": reference_timestamp or None,
            "current_rate_applied": use_current_rate,
            "historical_median_rate": str(median_rate),
            "expected_rate_sum": str(expected_rate_sum),
            "rate_uncertainty_p95": str(rate_uncertainty),
        }

    bitget_sum = D(estimates["bitget"]["expected_rate_sum"])
    mexc_sum = D(estimates["mexc"]["expected_rate_sum"])
    if rich_venue == "bitget":
        cash_flow = notional_usdt * (bitget_sum - mexc_sum)
    elif rich_venue == "mexc":
        cash_flow = notional_usdt * (mexc_sum - bitget_sum)
    else:
        raise ValueError("rich venue must be Bitget or MEXC")
    uncertainty = notional_usdt * (
        D(estimates["bitget"]["rate_uncertainty_p95"]) * int(estimates["bitget"]["settlements"])
        + D(estimates["mexc"]["rate_uncertainty_p95"]) * int(estimates["mexc"]["settlements"])
    )
    return cash_flow, uncertainty, estimates

def _legging_risk(
    rows: list[dict[str, Any]], *, asset: str, notional_usdt: Decimal
) -> tuple[Decimal, Decimal, dict[str, Any]]:
    rows, _ = screen_research_observations(rows)
    selected = []
    for row in rows:
        if str(row.get("base_asset", "")).upper() != asset.upper():
            continue
        try:
            selected.append((int(row["observed_at_ms"]), float(row["signed_spread_100_ln"])))
        except (KeyError, TypeError, ValueError):
            continue
    selected.sort()
    spread_changes = []
    bitget_returns = []
    mexc_returns = []
    for left, right in zip(selected, selected[1:]):
        elapsed_ms = right[0] - left[0]
        if not 30_000 <= elapsed_ms <= 90_000:
            continue
        spread_changes.append(abs(right[1] - left[1]))
    # Price-return risk is separately measured for both legs; a stable basis
    # does not imply that either venue's individual leg is low-risk.
    raw_rows = [
        row for row in rows
        if str(row.get("base_asset", "")).upper() == asset.upper()
        and row.get("quality_pass") is True
    ]
    raw_rows.sort(key=lambda row: int(row.get("observed_at_ms", 0) or 0))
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
            f"only {valid} synchronized one-minute spread/leg returns; "
            f"{MIN_SPREAD_CHANGES} required for legging-risk calibration"
        )
    p95_spread, p99_spread = _percentile(spread_changes, 0.95), _percentile(spread_changes, 0.99)
    p95_bitget, p99_bitget = _percentile(bitget_returns, 0.95), _percentile(bitget_returns, 0.99)
    p95_mexc, p99_mexc = _percentile(mexc_returns, 0.95), _percentile(mexc_returns, 0.99)
    p95_total = p95_spread + p95_bitget + p95_mexc
    p99_total = p99_spread + p99_bitget + p99_mexc
    return (
        notional_usdt * D(str(p95_total)) / D("100"),
        notional_usdt * D(str(p99_total)) / D("100"),
        {
            "observations": valid,
            "p95_abs_spread_change_pct_points": p95_spread,
            "p99_abs_spread_change_pct_points": p99_spread,
            "p95_bitget_abs_return_pct_points": p95_bitget,
            "p99_bitget_abs_return_pct_points": p99_bitget,
            "p95_mexc_abs_return_pct_points": p95_mexc,
            "p99_mexc_abs_return_pct_points": p99_mexc,
        },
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


def build_candidate_authorization(
    *,
    asset: str,
    candidate_forecast: dict[str, Any] | None,
    forecast_report: dict[str, Any] | None,
    depth_dir: Path,
    funding_observations_path: Path,
    research_observations_path: Path,
    now_ms: int,
    execution_risk_observations_path: Path | None = None,
    venue_balances_usdt: dict[str, Decimal] | None = None,
    target_notional_usdt: Decimal = TARGET_NOTIONAL_USDT,
    candidate_observation: dict[str, Any] | None = None,
) -> tuple[AuthorizedPairEntry, dict[str, Any]]:
    """Authorize a paper entry from execution evidence; forecasts are optional diagnostics."""
    exploratory_mode = candidate_observation is not None
    if exploratory_mode:
        if candidate_forecast is not None or forecast_report is not None:
            raise ValueError("exploratory paper entries cannot be mixed with forecast authorization inputs")
        if candidate_observation.get("quality_pass") is not True:
            raise ValueError("candidate observation did not pass the research-quality screen")
        if str(candidate_observation.get("base_asset", "")).upper() != asset.upper():
            raise ValueError("candidate observation asset does not match the requested contract")
        candidate_stamp = int(candidate_observation["observed_at_ms"])
        candidate_spread = D(str(candidate_observation["signed_spread_100_ln"]))
        rich_venue = str(candidate_observation.get("rich_venue", "")).lower()
        horizon_hours = 24
        observation_age_ms = now_ms - candidate_stamp
        if (
            candidate_stamp <= 0
            or observation_age_ms < -1_000
            or observation_age_ms > MAX_CANDIDATE_OBSERVATION_AGE_MS
            or not candidate_spread.is_finite()
            or candidate_spread == 0
        ):
            raise ValueError("candidate observation must be recent, finite and nonzero")
        if rich_venue not in {"bitget", "mexc"}:
            raise ValueError("candidate observation has no valid rich-venue direction")
    else:
        if candidate_forecast is None or forecast_report is None:
            raise ValueError("validated candidate forecast inputs are required outside exploratory paper mode")
        if candidate_forecast.get("holdout_validated") is not True:
            raise ValueError("candidate walk-forward forecast is not validated")
        _validate_forecast_report(forecast_report, candidate_forecast, now_ms=now_ms)
        candidate_stamp = int(candidate_forecast["latest_observed_at_ms"])
        candidate_spread = D(str(candidate_forecast["latest_signed_spread_100_ln"]))
        rich_venue = str(candidate_forecast.get("rich_venue", "")).lower()
        horizon_hours = int(candidate_forecast["horizon_hours"])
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
    if int(latest_research["observed_at_ms"]) != candidate_stamp:
        raise ValueError("candidate feature does not match the latest screened research observation")
    current_spread = D("100") * (bitget_book.mid_price / mexc_book.mid_price).ln()
    current_rich_venue = "bitget" if current_spread > 0 else "mexc" if current_spread < 0 else ""
    if not rich_venue or current_rich_venue != rich_venue:
        raise ValueError("current executable books disagree with the observed rich-venue direction")
    if candidate_spread == 0:
        raise ValueError("candidate observation spread is zero")
    spread_scale_ratio = abs(current_spread / candidate_spread)
    if spread_scale_ratio < D("0.5") or spread_scale_ratio > D("2"):
        raise ValueError("current executable spread magnitude is outside the screened observation tolerance")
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

    funding_rows = _read_jsonl(funding_observations_path)
    funding_cash, funding_uncertainty, funding_details = _funding_forecast(
        funding_rows,
        asset=asset,
        bitget_symbol=bitget_symbol,
        mexc_symbol=mexc_symbol,
        rich_venue=rich_venue,
        horizon_hours=horizon_hours,
        notional_usdt=effective_target_notional,
        now_ms=now_ms,
    )
    risk_rows = (
        research_rows
        if execution_risk_observations_path is None
        else screen_research_observations(
            _read_jsonl(execution_risk_observations_path)
        )[0]
    )
    execution_delay, legging_risk, delay_details = _legging_risk(
        risk_rows, asset=asset, notional_usdt=effective_target_notional
    )

    exit_slippage = sum(
        (
            max(D("0"), item.fill.quantity_base * (item.fill.average_price - item.reference_mid))
            if item.fill.side is OrderSide.BUY
            else max(D("0"), item.fill.quantity_base * (item.reference_mid - item.fill.average_price))
        )
        for item in exit_fills
    )
    forecast: ConvergenceForecast | None = None
    if exploratory_mode:
        # The trial has no modelled expected return; retain funding uncertainty
        # as an explicit reserve and record realized P&L from paper exits.
        model_uncertainty = funding_uncertainty
    else:
        assert candidate_forecast is not None and forecast_report is not None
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
        point_probability = D(str(candidate_forecast["holdout_probability_calibrated"]))
        conservative_probability = D(str(candidate_forecast["conservative_convergence_probability"]))
        scenario_spread = max(
            abs(scenarios[i].gross_pnl_usdt - scenarios[j].gross_pnl_usdt)
            for i in range(len(scenarios))
            for j in range(i + 1, len(scenarios))
        )
        model_uncertainty = max(D("0"), point_probability - conservative_probability) * scenario_spread
        model_uncertainty += funding_uncertainty
    capital_lockup = (
        PAPER_CAPITAL_USDT * CAPITAL_APR_ASSUMPTION * D(horizon_hours) / D("8760")
    )

    summary = json.loads((depth_dir / "summary.json").read_text(encoding="utf-8"))
    (
        bitget_offset,
        mexc_offset,
        bitget_uncertainty,
        mexc_uncertainty,
    ) = _read_clock_calibrations(summary)
    if exploratory_mode:
        frictions = build_trade_friction(
            entry_fills=entry_fills,
            exit_fills=exit_fills,
            funding_cash_flow_usdt=funding_cash,
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=execution_delay,
            capital_lockup_cost_usdt=capital_lockup,
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=legging_risk,
            emergency_exit_reserve_usdt=max(exit_slippage * D("2"), emergency_stress.emergency_unwind_cost_usdt),
            model_uncertainty_reserve_usdt=model_uncertainty,
            other_costs_usdt=D("0"),
        )
        validate_pair_execution_books(
            bitget_book=bitget_book,
            mexc_book=mexc_book,
            now_ms=now_ms,
            bitget_clock_offset_ms=bitget_offset,
            mexc_clock_offset_ms=mexc_offset,
            bitget_clock_uncertainty_ms=bitget_uncertainty,
            mexc_clock_uncertainty_ms=mexc_uncertainty,
        )
        authorization = AuthorizedPairEntry(
            pair_entry=pair_entry,
            forecast=None,
            frictions=frictions,
            decision=None,
            entry_fills=tuple(entry_fills),
            exit_fills=tuple(exit_fills),
            authorization_mode="exploratory_paper_only",
        )
    else:
        assert forecast is not None
        authorization = authorize_pair_entry(
            pair_entry=pair_entry,
            bitget_book=bitget_book,
            mexc_book=mexc_book,
            entry_fills=entry_fills,
            exit_fills=exit_fills,
            funding_cash_flow_usdt=funding_cash,
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=execution_delay,
            capital_lockup_cost_usdt=capital_lockup,
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=legging_risk,
            emergency_exit_reserve_usdt=max(exit_slippage * D("2"), emergency_stress.emergency_unwind_cost_usdt),
            model_uncertainty_reserve_usdt=model_uncertainty,
            other_costs_usdt=D("0"),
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
        "authorization_mode": authorization.authorization_mode,
        "forecast_available": authorization.forecast is not None,
        "profitability_gate_applied": authorization.decision is not None,
        "expected_gross_pnl_usdt": (
            str(authorization.decision.expected_gross_pnl_usdt)
            if authorization.decision is not None else None
        ),
        "net_frictions_usdt": str(authorization.frictions.net_frictions_usdt),
        "expected_net_pnl_usdt": (
            str(authorization.decision.expected_net_pnl_usdt)
            if authorization.decision is not None else None
        ),
        "approved": (
            authorization.decision.approved
            if authorization.decision is not None else None
        ),
        "absolute_observed_spread_100_ln": str(abs(current_spread)),
        "current_spread_100_ln": str(current_spread),
        "funding_horizon_hours": horizon_hours,
        "funding_forecast": funding_details,
        "funding_cash_flow_usdt": str(funding_cash),
        "funding_uncertainty_reserve_usdt": str(funding_uncertainty),
        "legging_risk": delay_details,
        "execution_delay_cost_usdt": str(execution_delay),
        "legging_risk_reserve_usdt": str(legging_risk),
        "capital_lockup_apr_assumption": str(CAPITAL_APR_ASSUMPTION),
        "paper_margin_per_venue_usdt": str(PAPER_MARGIN_PER_VENUE_USDT),
        "paper_leverage_per_leg": str(PAPER_LEVERAGE),
        "capital_lockup_cost_usdt": str(capital_lockup),
        "pre_funded_both_venues_assumption": True,
        "minimum_net_profit_usdt": (
            str(MINIMUM_NET_PROFIT_USDT) if authorization.decision is not None else None
        ),
        "sequential_execution_stress": {
            "entry_second_leg_depth_haircut": "0.25",
            "emergency_second_leg_depth_haircut": "0.75",
            "entry_replay_complete": sequential.complete,
            "emergency_replay_complete": emergency_stress.complete,
            "emergency_unwind_cost_usdt": str(emergency_stress.emergency_unwind_cost_usdt),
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
    rich_leg_mark_to_market_pnl_usdt: Decimal
    cheap_leg_mark_to_market_pnl_usdt: Decimal
    per_venue_margin_loss_guard_usdt: Decimal
    switching_cost_usdt: Decimal
    remaining_horizon_hours: Decimal


def _realized_funding_since_entry(
    rows: list[dict[str, Any]],
    *,
    asset: str,
    bitget_symbol: str,
    mexc_symbol: str,
    position: PaperPosition,
    now_ms: int,
) -> tuple[Decimal, Decimal, dict[str, Any]]:
    cash_by_venue: dict[str, Decimal] = {}
    uncertainty_by_venue: dict[str, Decimal] = {}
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
        recent_rates = [D(str(row["funding_rate"])) for row in historical[-24:]]
        median_rate = D(str(statistics.median(recent_rates)))
        deviations = [abs(float(rate - median_rate)) for rate in recent_rates]
        p95_deviation = D(str(_percentile(deviations, 0.95)))
        notional = entry_fill.notional_usdt
        cash_by_venue[venue] = notional * realized_rate_sum
        uncertainty_by_venue[venue] = notional * p95_deviation * count
        detail[venue] = {
            "settlements_reconciled": count,
            "realized_rate_sum": str(realized_rate_sum),
            "cash_flow_usdt": str(
                cash_by_venue[venue]
                if venue == position.rich_venue
                else -cash_by_venue[venue]
            ),
            "funding_interval_hours": interval_hours,
            "uncertainty_reserve_usdt": str(uncertainty_by_venue[venue]),
        }

    # The rich leg is short (receives positive funding); the cheap leg is long.
    if position.rich_venue == "bitget":
        cash_flow = cash_by_venue["bitget"] - cash_by_venue["mexc"]
    else:
        cash_flow = cash_by_venue["mexc"] - cash_by_venue["bitget"]
    uncertainty = uncertainty_by_venue["bitget"] + uncertainty_by_venue["mexc"]
    return cash_flow, uncertainty, detail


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
    rich_leg_mark_to_market = (
        position.rich_entry_fill.notional_usdt - rich_fill.notional_usdt
    )
    cheap_leg_mark_to_market = (
        cheap_fill.notional_usdt - position.cheap_entry_fill.notional_usdt
    )
    margin_loss_guard = -(PAPER_MARGIN_PER_VENUE_USDT * D("0.20"))
    # The legs are margined independently at their respective venues. A gain
    # on one leg must never conceal a dangerous loss on the other leg.
    if rich_leg_mark_to_market <= margin_loss_guard:
        reasons.append("rich_venue_margin_loss_guard")
    if cheap_leg_mark_to_market <= margin_loss_guard:
        reasons.append("cheap_venue_margin_loss_guard")

    funding_rows = _read_jsonl(funding_observations_path)
    bitget_symbol_for_funding = bitget_symbol
    mexc_symbol_for_funding = mexc_symbol
    funding_cash, funding_uncertainty, funding_detail = _realized_funding_since_entry(
        funding_rows,
        asset=position.symbol,
        bitget_symbol=bitget_symbol_for_funding,
        mexc_symbol=mexc_symbol_for_funding,
        position=position,
        now_ms=now_ms,
    )
    exit_slippage = sum(
        (
            max(D("0"), item.fill.quantity_base * (item.fill.average_price - item.reference_mid))
            if item.fill.side is OrderSide.BUY
            else max(D("0"), item.fill.quantity_base * (item.reference_mid - item.fill.average_price))
        )
        for item in (rich_exit, cheap_exit)
    )
    elapsed_hours = D(str(max(0, elapsed_ms) / 3_600_000))
    remaining_horizon_hours = max(
        D("0"), D(str(maximum_holding_hours)) - elapsed_hours
    )
    capital_lockup = PAPER_CAPITAL_USDT * CAPITAL_APR_ASSUMPTION * elapsed_hours / D("8760")
    emergency_reserve = exit_slippage * D("2")
    funding_cash_flow_by_venue = {
        venue: Decimal(str(funding_detail.get(venue, {}).get("cash_flow_usdt", "0")))
        for venue in ("bitget", "mexc")
    }
    additional_costs_by_venue = {
        venue: (
            capital_lockup / Decimal("2")
            + emergency_reserve / Decimal("2")
            + Decimal(str(funding_detail.get(venue, {}).get("uncertainty_reserve_usdt", "0")))
        )
        for venue in ("bitget", "mexc")
    }
    venue_funding_uncertainty = sum(
        (
            Decimal(str(funding_detail.get(venue, {}).get("uncertainty_reserve_usdt", "0")))
            for venue in ("bitget", "mexc")
        ),
        Decimal("0"),
    )
    if sum(funding_cash_flow_by_venue.values(), Decimal("0")) != funding_cash:
        raise ValueError("funding_cash_flow_venue_reconciliation_failed")
    if venue_funding_uncertainty != funding_uncertainty:
        raise ValueError("funding_uncertainty_venue_reconciliation_failed")
    additional_costs = sum(additional_costs_by_venue.values(), Decimal("0"))
    mark_to_market = rich_leg_mark_to_market + cheap_leg_mark_to_market
    exit_fees = rich_fill.notional_usdt * rich_fee + cheap_fill.notional_usdt * cheap_fee
    net_mark_to_market = (
        mark_to_market - position.entry_fees_usdt - exit_fees
        - additional_costs + funding_cash
    )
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
        rich_leg_mark_to_market_pnl_usdt=rich_leg_mark_to_market,
        cheap_leg_mark_to_market_pnl_usdt=cheap_leg_mark_to_market,
        per_venue_margin_loss_guard_usdt=margin_loss_guard,
        switching_cost_usdt=rich_exit.fill.notional_usdt * rich_fee
        + cheap_exit.fill.notional_usdt * cheap_fee
        + additional_costs,
        remaining_horizon_hours=remaining_horizon_hours,
    )
