"""Evidence-driven portfolio decision layer for the unified paper cycle.

This module computes causal, trailing spread diagnostics from persisted
observations and turns them into explicit portfolio decisions. It never
converts descriptive event-study frequencies into forecast probabilities.
Entry remains blocked until independently validated forecast and complete
trade-friction evidence are present.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, pstdev
from typing import Any


MIN_HISTORY = 30


def _read_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("quality_pass") is True:
                rows.append(row)
    return rows


def _trailing_metrics(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    valid: list[tuple[int, float]] = []
    for row in rows:
        try:
            stamp = int(row["observed_at_ms"])
            spread = float(row["signed_spread_100_ln"])
            if stamp > 0 and math.isfinite(spread):
                valid.append((stamp, spread))
        except (KeyError, TypeError, ValueError):
            continue
    valid.sort(key=lambda item: item[0])
    if not valid:
        return None
    latest_stamp, latest = valid[-1]
    history = [value for stamp, value in valid[:-1] if stamp < latest_stamp]
    result: dict[str, Any] = {
        "observations_before_latest": len(history),
        "latest_spread_100_ln": latest,
        "latest_observed_at_ms": latest_stamp,
        "rich_venue": "bitget" if latest > 0 else "mexc" if latest < 0 else None,
        "z_score": None,
        "historical_percentile": None,
        "history_sufficient": len(history) >= MIN_HISTORY,
    }
    if len(history) >= MIN_HISTORY:
        center = mean(history)
        deviation = pstdev(history)
        if deviation > 0:
            result["z_score"] = (latest - center) / deviation
        result["historical_percentile"] = sum(x <= latest for x in history) / len(history)
    return result


def decide_cycle(
    *,
    summary: dict[str, Any],
    state_dir: Path,
    previous_portfolio: dict[str, Any],
) -> dict[str, Any]:
    """Produce one auditable decision per cycle without optimistic imputations."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in _read_rows(state_dir / "research_observations.jsonl"):
        asset = str(row.get("base_asset") or "").upper()
        if asset:
            grouped[asset].append(row)

    candidates: list[dict[str, Any]] = []
    for asset, rows in grouped.items():
        metrics = _trailing_metrics(rows)
        if metrics is None:
            continue
        candidates.append({"base_asset": asset, **metrics})
    candidates.sort(
        key=lambda item: abs(item["z_score"]) if item["z_score"] is not None else -1,
        reverse=True,
    )

    blockers = [
        "chronological independent holdout validation and calibrated forecast are absent",
        "complete candidate-specific round-trip friction is not available in the decision input",
        "funding cash-flow forecast over the intended holding horizon is not reconciled",
        "venue-specific deployable balances, transfer delay and capital-lockup costs are not modeled",
        "paired partial-fill, sequential-leg and emergency-unwind outcomes are not connected to portfolio execution",
    ]
    open_count = int(previous_portfolio.get("open_positions_count", 0) or 0)
    if open_count:
        action = "HOLD"
        reason = "an existing position is preserved; fresh synchronized executable books and reconciled exit costs are not supplied to this cycle"
    elif not summary.get("input_present"):
        action = "NO_TRADE"
        reason = "current paired market capture is missing"
    elif not candidates:
        action = "NO_TRADE"
        reason = "no valid historical spread observations are available"
    else:
        action = "NO_TRADE"
        reason = "candidate diagnostics are not forecasts; hard profitability and execution gates remain unsatisfied"

    return {
        "engine": "evidence_driven_portfolio_decision_v1",
        "decision": action,
        "reason": reason,
        "candidate_count": len(candidates),
        "candidates": candidates[:50],
        "minimum_history_observations": MIN_HISTORY,
        "entry_authorized": False,
        "activation_blockers": blockers,
        "portfolio_open_positions": open_count,
        "policy": {
            "one_underlying_at_a_time": True,
            "equal_usdt_notional_legs": True,
            "averaging": False,
            "pyramiding": False,
            "real_orders": False,
            "unknown_costs_imputed_as_zero": False,
        },
    }
