"""Conservative $10-per-leg executable depth and known-fee diagnostics.

This report is a cost screen only. It never authorizes or books paper positions.
"""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

TARGET_NOTIONAL = Decimal("10")
MAX_BOOK_AGE_MS = 120_000
MAX_RECEIVE_SKEW_MS = 10_000


def _walk_notional(levels: list[list[str]], target: Decimal) -> tuple[Decimal, Decimal]:
    remaining, quantity, notional = target, Decimal("0"), Decimal("0")
    for row in levels:
        price, qty = Decimal(str(row[0])), Decimal(str(row[2]))
        if price <= 0 or qty <= 0:
            continue
        take = min(remaining, price * qty)
        quantity += take / price
        notional += take
        remaining -= take
        if remaining <= Decimal("1e-12"):
            return quantity, notional
    raise ValueError(f"insufficient_depth_for_{target}_USDT")


def _walk_quantity(levels: list[list[str]], quantity: Decimal) -> tuple[Decimal, Decimal]:
    remaining, notional = quantity, Decimal("0")
    for row in levels:
        price, qty = Decimal(str(row[0])), Decimal(str(row[2]))
        if price <= 0 or qty <= 0:
            continue
        take = min(remaining, qty)
        notional += take * price
        remaining -= take
        if remaining <= Decimal("1e-12"):
            return notional, notional / quantity
    raise ValueError("insufficient_depth_to_close_full_entry_quantity")


def build_report(capture_dir: Path, output: Path, *, now_ms: int | None = None) -> dict[str, Any]:
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    inventory: dict[tuple[str, str], dict[str, str]] = {}
    with (capture_dir / "venue_contract_inventory.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            inventory[(row["exchange"], row["symbol"])] = row
    common: list[dict[str, str]] = []
    with (capture_dir / "common_universe.csv").open(encoding="utf-8", newline="") as handle:
        common = list(csv.DictReader(handle))
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    with (capture_dir / "depth_snapshots.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
                key = (str(row["exchange"]), str(row["symbol"]))
                if key not in latest or int(row["received_timestamp_ms"]) > int(latest[key]["received_timestamp_ms"]):
                    latest[key] = row
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue

    evaluated: list[dict[str, Any]] = []
    reasons: dict[str, int] = {}
    for pair in common:
        asset = pair["base_asset"]
        bsym, msym = pair["bitget_symbol"], pair["mexc_symbol"]
        b = latest.get(("bitget", bsym))
        m = latest.get(("mexc", msym))
        reason = None
        if b is None or m is None:
            reason = "missing_paired_depth_snapshot"
        else:
            bage = now_ms - int(b["received_timestamp_ms"])
            mage = now_ms - int(m["received_timestamp_ms"])
            skew = abs(int(b["received_timestamp_ms"]) - int(m["received_timestamp_ms"]))
            if min(bage, mage) < -1000 or max(bage, mage) > MAX_BOOK_AGE_MS:
                reason = "stale_or_future_depth_snapshot"
            elif skew > MAX_RECEIVE_SKEW_MS:
                reason = "paired_snapshot_receive_skew"
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        assert b is not None and m is not None
        try:
            bmid = (Decimal(b["bids"][0][0]) + Decimal(b["asks"][0][0])) / 2
            mmid = (Decimal(m["bids"][0][0]) + Decimal(m["asks"][0][0])) / 2
            price_ratio = bmid / mmid
            if price_ratio < Decimal("0.5") or price_ratio > Decimal("2"):
                reasons["contract_identity_or_price_scale_anomaly"] = reasons.get("contract_identity_or_price_scale_anomaly", 0) + 1
                continue
            rich_venue, rich_book, cheap_book = (
                ("bitget", b, m) if bmid > mmid else ("mexc", m, b)
            )
            rich_symbol = bsym if rich_venue == "bitget" else msym
            cheap_venue = "mexc" if rich_venue == "bitget" else "bitget"
            cheap_symbol = msym if rich_venue == "bitget" else bsym
            rich_inv = inventory[(rich_venue, rich_symbol)]
            cheap_inv = inventory[(cheap_venue, cheap_symbol)]
            rich_entry_qty, rich_entry_notional = _walk_notional(rich_book["bids"], TARGET_NOTIONAL)
            cheap_entry_qty, cheap_entry_notional = _walk_notional(cheap_book["asks"], TARGET_NOTIONAL)
            rich_exit_notional, rich_exit_vwap = _walk_quantity(rich_book["asks"], rich_entry_qty)
            cheap_exit_notional, cheap_exit_vwap = _walk_quantity(cheap_book["bids"], cheap_entry_qty)
            rich_entry_vwap = rich_entry_notional / rich_entry_qty
            cheap_entry_vwap = cheap_entry_notional / cheap_entry_qty
            gross = (rich_entry_vwap - rich_exit_vwap) * rich_entry_qty + (cheap_exit_vwap - cheap_entry_vwap) * cheap_entry_qty
            fee_rates = [Decimal(rich_inv["taker_fee_rate"]), Decimal(cheap_inv["taker_fee_rate"])]
            if any(not x.is_finite() or x < 0 for x in fee_rates):
                raise ValueError("invalid_taker_fee_metadata")
            fees = (
                rich_entry_notional * fee_rates[0] + rich_exit_notional * fee_rates[0]
                + cheap_entry_notional * fee_rates[1] + cheap_exit_notional * fee_rates[1]
            )
            evaluated.append({
                "base_asset": asset,
                "bitget_symbol": bsym,
                "mexc_symbol": msym,
                "rich_venue": rich_venue,
                "target_notional_per_leg_usdt": str(TARGET_NOTIONAL),
                "rich_entry_vwap": str(rich_entry_vwap),
                "cheap_entry_vwap": str(cheap_entry_vwap),
                "rich_exit_vwap": str(rich_exit_vwap),
                "cheap_exit_vwap": str(cheap_exit_vwap),
                "gross_immediate_round_trip_pnl_usdt": str(gross),
                "known_taker_fees_usdt": str(fees),
                "immediate_round_trip_after_known_fees_usdt": str(gross - fees),
                "funding_cost": "unknown_not_included",
                "transfer_and_capital_opportunity_cost": "unknown_not_included",
                "complete_profitability_cost_model": False,
                "paper_entry_authorized": False,
            })
        except (ValueError, KeyError, ArithmeticError) as exc:
            reason = f"depth_or_fee_model_rejected:{exc}"
            reasons[reason] = reasons.get(reason, 0) + 1

    report = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "target_notional_per_leg_usdt": str(TARGET_NOTIONAL),
        "max_book_age_ms": MAX_BOOK_AGE_MS,
        "max_pair_receive_skew_ms": MAX_RECEIVE_SKEW_MS,
        "common_universe_count": len(common),
        "paired_depth_snapshots_available": len(latest),
        "fully_evaluated_pairs": len(evaluated),
        "rejected_pair_count": sum(reasons.values()),
        "rejection_reasons": reasons,
        "diagnostic_pairs": evaluated,
        "method": "latest paired full-depth snapshots; walk $10 entry on rich bid and cheap ask; immediately close exact base quantities on rich ask and cheap bid; charge both entry and exit taker fees from public contract metadata",
        "paper_entry_authorized": False,
        "limitations": [
            "Immediate round-trip is an execution-friction diagnostic, not a convergence profit forecast.",
            "Funding cash flows are captured separately and are not included in this report.",
            "Capital transfer and unavailable-capital opportunity costs are not estimated from public market data.",
            "Snapshots are sampled observations; sequential-leg latency and partial execution under changing books are not replayed.",
            "Cross-venue mid-price ratios outside [0.5, 2.0] are quarantined as likely identity or price-scale anomalies.",
            "A complete validated forecast and authorization object remain required.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = build_report(args.capture_dir, args.output)
    print(json.dumps({key: report[key] for key in ("common_universe_count", "fully_evaluated_pairs", "rejected_pair_count", "rejection_reasons", "paper_entry_authorized")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
