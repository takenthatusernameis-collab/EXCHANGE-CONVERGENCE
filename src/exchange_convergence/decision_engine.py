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

from .observation_quality import screen_research_observations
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
            if isinstance(row, dict):
                rows.append(row)
    return screen_research_observations(rows)[0]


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


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def decide_cycle(
    *,
    summary: dict[str, Any],
    state_dir: Path,
    previous_portfolio: dict[str, Any],
    execution_cost_report_path: Path | None = None,
    funding_summary_path: Path | None = None,
    event_study_report_path: Path | None = None,
    forecast_report_path: Path | None = None,
) -> dict[str, Any]:
    """Produce one auditable decision per cycle without optimistic imputations."""
    execution_report = _read_json(execution_cost_report_path)
    funding_report = _read_json(funding_summary_path)
    event_report = _read_json(event_study_report_path)
    forecast_report = _read_json(forecast_report_path)
    raw_forecasts = forecast_report.get("candidate_forecasts", {})
    forecasts_by_asset = raw_forecasts if isinstance(raw_forecasts, dict) else {}
    execution_by_asset = {
        str(row.get("base_asset", "")).upper(): row
        for row in execution_report.get("diagnostic_pairs", [])
        if isinstance(row, dict) and row.get("base_asset")
    }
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
        execution = execution_by_asset.get(asset, {})
        candidates.append({
            "base_asset": asset,
            **metrics,
            "validated_forecast": forecasts_by_asset.get(asset),
            "execution_cost_evidence": {
                "available": bool(execution),
                "immediate_round_trip_after_known_fees_usdt": execution.get(
                    "immediate_round_trip_after_known_fees_usdt"
                ),
                "complete_profitability_cost_model": execution.get(
                    "complete_profitability_cost_model", False
                ),
                "paper_entry_authorized": execution.get("paper_entry_authorized", False),
            },
        })
    candidates.sort(
        key=lambda item: abs(item["z_score"]) if item["z_score"] is not None else -1,
        reverse=True,
    )

    blockers = [
        "chronological independent holdout validation and calibrated forecast are absent"
        if forecast_report.get("holdout_validated") is not True
        else "validated forecast has no candidate-specific scenario output for the current opportunity"
        if not forecasts_by_asset
        else "",
        "complete candidate-specific round-trip friction is not available in the decision input"
        if execution_report.get("paper_entry_authorized") is not True
        else "execution report does not supply the complete profitability authorization object",
        "funding cash-flow forecast over the intended holding horizon is not reconciled"
        if funding_report.get("holding_horizon_cash_flows_reconciled") is not True
        else "funding evidence is not joined to the candidate-level forecast",
        "venue-specific deployable balances, transfer delay and capital-lockup costs are not modeled",
        "paired partial-fill, sequential-leg and emergency-unwind outcomes are not connected to portfolio execution",
    ]
    blockers = [item for item in blockers if item]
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
        "evidence_inputs": {
            "execution_cost_report_present": bool(execution_report),
            "execution_pairs_fully_evaluated": execution_report.get("fully_evaluated_pairs", 0),
            "funding_summary_present": bool(funding_report),
            "funding_summary_status": funding_report.get("status", "unknown"),
            "event_study_report_present": bool(event_report),
            "walk_forward_forecast_report_present": bool(forecast_report),
            "walk_forward_forecast_status": forecast_report.get("status", "unknown"),
            "walk_forward_holdout_validated": forecast_report.get("holdout_validated") is True,
            "walk_forward_candidate_forecast_count": len(forecasts_by_asset) if isinstance(forecasts_by_asset, dict) else 0,
        },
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
