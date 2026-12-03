"""Unified, fail-closed paper-simulation cycle and durable portfolio state.

This runner can book simulated paired fills only after independent forecast,
fresh-book, funding, cost and sequential-execution gates pass. It has no
private exchange API or real-order capability.
"""
from __future__ import annotations

import argparse
import json
import os
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .capital import PAPER_CAPITAL_USDT
from .decision_engine import decide_cycle
from .paper import PaperLedger
from .portfolio_execution import build_candidate_authorization, build_exit_plan
from .operational_reliability import evaluate_operational_reliability
from .equity_curve import update_equity_curve


INITIAL_CAPITAL_USDT = float(PAPER_CAPITAL_USDT)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _execution_candidate_scope(
    depth_dir: Path | None,
    forecast_data: dict[str, Any],
    *,
    require_refresh_summary: bool,
) -> tuple[set[str], dict[str, Any]]:
    """Allow entries only for forecasts updated from this cycle's fresh refresh."""
    forecasts = forecast_data.get("candidate_forecasts")
    all_candidates = {
        str(asset).upper() for asset in forecasts
    } if isinstance(forecasts, dict) else set()
    root = _read_json(depth_dir / "summary.json") if depth_dir else {}
    refresh = root.get("candidate_scoped_rest_refresh")
    feature_refresh = forecast_data.get("candidate_feature_refresh")
    if (
        not isinstance(refresh, dict)
        or not isinstance(refresh.get("selected_candidate_assets"), list)
        or not isinstance(feature_refresh, dict)
        or not isinstance(feature_refresh.get("updated_candidate_assets"), list)
    ):
        if require_refresh_summary:
            return set(), {
                "mode": "fail_closed_missing_fresh_feature_refresh",
                "candidate_forecast_count": len(all_candidates),
                "eligible_candidate_count": 0,
                "deferred_candidate_count": len(all_candidates),
                "required": True,
                "required_summary_missing": True,
                "block_reason": (
                    "fresh candidate-book or feature-refresh metadata missing; "
                    "new paper entries suppressed"
                ),
            }
        return all_candidates, {
            "mode": "legacy_unscoped_compatibility",
            "candidate_forecast_count": len(all_candidates),
            "eligible_candidate_count": len(all_candidates),
            "deferred_candidate_count": 0,
            "required": False,
            "required_summary_missing": False,
        }

    selected = {
        str(asset).upper() for asset in refresh["selected_candidate_assets"]
    }
    diagnostics = refresh.get("diagnostics")
    refreshed = {
        str(row.get("base_asset", "")).upper()
        for row in diagnostics
        if isinstance(row, dict)
        and row.get("status") == "refreshed"
        and row.get("quality_pass") is True
        and row.get("funding_refresh_status") == "complete"
    } if isinstance(diagnostics, list) else set()
    updated = {
        str(asset).upper() for asset in feature_refresh["updated_candidate_assets"]
    }
    eligible = all_candidates & selected & refreshed & updated
    deferred = all_candidates - eligible
    return eligible, {
        "mode": "validated_forecast_with_fresh_rest_feature_shortlist",
        "candidate_forecast_count": len(all_candidates),
        "execution_shortlist_limit": refresh.get("max_execution_candidates"),
        "selected_candidate_assets": sorted(selected),
        "fresh_paired_book_and_funding_assets": sorted(refreshed),
        "updated_candidate_assets": sorted(updated),
        "eligible_candidate_assets": sorted(eligible),
        "eligible_candidate_count": len(eligible),
        "refresh_failed_candidate_count": len(selected - refreshed),
        "feature_refresh_failed_candidate_count": len(selected - updated),
        "deferred_candidate_count": len(deferred),
        "required": require_refresh_summary,
        "required_summary_missing": False,
    }


def run_cycle(
    *,
    observation_summary: Path,
    state_dir: Path,
    run_id: str,
    run_attempt: str = "1",
    execution_cost_report: Path | None = None,
    funding_summary: Path | None = None,
    event_study_report: Path | None = None,
    forecast_report: Path | None = None,
    depth_dir: Path | None = None,
    funding_observations: Path | None = None,
    incremental_depth_canary_summary: Path | None = None,
    require_candidate_refresh_summary: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist an idempotent cycle record and a conservative portfolio snapshot."""
    state_dir.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    timestamp = now.astimezone(timezone.utc).isoformat()
    cycle_id = f"{run_id}:{run_attempt}"
    summary = _read_json(observation_summary)
    input_present = bool(summary.get("input_present"))
    counts = summary.get("counts") if isinstance(summary.get("counts"), dict) else {}
    candidates = (
        summary.get("diagnostic_ranked_candidates")
        if isinstance(summary.get("diagnostic_ranked_candidates"), list)
        else []
    )
    blockers = (
        summary.get("activation_blockers")
        if isinstance(summary.get("activation_blockers"), list)
        else []
    )
    if not summary:
        blockers = ["shadow observation summary missing or unreadable"]
    if not input_present:
        blockers = [*blockers, "current paired capture input missing"]

    state_path = state_dir / "portfolio_state.json"
    ledger_path = state_dir / "paper_cycle_events.jsonl"
    position_ledger_path = state_dir / "paper_positions.jsonl"
    previous = _read_json(state_path)
    position_ledger = PaperLedger(position_ledger_path)
    open_positions = position_ledger.open_positions
    if int(previous.get("open_positions_count", 0) or 0) > 0 and not position_ledger_path.exists():
        raise ValueError("persisted portfolio reports open positions but the append-only position ledger is missing")

    prior_initial_capital = float(
        previous.get("initial_capital_usdt") or INITIAL_CAPITAL_USDT
    )
    original_initial_capital = float(
        previous.get("original_initial_capital_usdt", prior_initial_capital)
    )
    initial_capital = max(prior_initial_capital, INITIAL_CAPITAL_USDT)
    capital_contribution_this_cycle = 0.0
    historical_cycle_rows: list[dict[str, Any]] = []
    seen_cycle_ids: set[str] = set()
    if ledger_path.exists():
        with ledger_path.open(encoding="utf-8") as ledger:
            for line in ledger:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    historical_cycle_rows.append(row)
                    if row.get("cycle_id"):
                        seen_cycle_ids.add(str(row["cycle_id"]))

    # A legacy paper balance may be topped up only when the append-only records
    # prove that no trade was ever opened or closed. Never rebase realized P&L,
    # open exposure, or an incomplete historical ledger.
    if prior_initial_capital < INITIAL_CAPITAL_USDT:
        # Legacy cycle rows may predate the explicit closed-position counter.
        # Missing fields are accepted as zero only when the append-only position
        # ledger exists and is empty; if it is missing or contains any record,
        # migration remains fail-closed. This preserves the no-trade proof.
        position_ledger_is_empty = (
            position_ledger_path.is_file()
            and not any(
                line.strip()
                for line in position_ledger_path.read_text(encoding="utf-8").splitlines()
            )
        )
        history_proves_no_trades = position_ledger_is_empty and all(
            any(
                field in row
                for field in (
                    "paper_positions_opened_this_cycle",
                    "paper_positions_closed_this_cycle",
                )
            )
            and all(
                int(row.get(field, 0) or 0) == 0
                for field in (
                    "paper_positions_opened_this_cycle",
                    "paper_positions_closed_this_cycle",
                )
            )
            for row in historical_cycle_rows
        )
        historical_trade_activity = bool(
            open_positions
            or position_ledger.closed_positions
            or int(previous.get("open_positions_count", 0) or 0) > 0
            or previous.get("open_positions")
        )
        if historical_trade_activity or not history_proves_no_trades:
            raise ValueError(
                "paper capital increase blocked: existing trade history or position "
                "state prevents a safe no-trade capital migration"
            )
        capital_contribution_this_cycle = INITIAL_CAPITAL_USDT - prior_initial_capital
        initial_capital = INITIAL_CAPITAL_USDT

    cumulative_capital_contributions = (
        float(previous.get("cumulative_capital_contributions_usdt", 0.0) or 0.0)
        + capital_contribution_this_cycle
    )
    unrealized_pnl: Decimal | None = None if open_positions else Decimal("0")
    equity_status = (
        "unrealized_pnl_unavailable_fresh_cycle_not_yet_marked"
        if open_positions else "realized_only_no_open_positions"
    )
    realized_pnl = float(sum(
        (position.realized_net_pnl_usdt for position in position_ledger.closed_positions),
        start=Decimal("0"),
    ))
    realized_equity = initial_capital + realized_pnl
    peak_equity = max(float(previous.get("peak_equity_usdt", initial_capital)), realized_equity)
    drawdown_pct = max(0.0, (peak_equity - realized_equity) / peak_equity * 100) if peak_equity > 0 else 0.0
    max_drawdown = max(float(previous.get("max_drawdown_pct", 0.0)), drawdown_pct)

    operational_reliability = evaluate_operational_reliability(
        state_dir=state_dir,
        previous_portfolio=previous,
        canary_summary_path=incremental_depth_canary_summary,
        run_id=str(run_id),
        run_attempt=str(run_attempt),
        now=now,
    )
    # Multi-day operational reliability is monitored, not used to suppress
    # exploratory paper entries. Each entry still has to pass the independent
    # forecast, current paired-book, funding, cost, margin and execution gates.
    blockers = [
        item for item in blockers
        if "multi-day scheduled capture, state persistence and gap-recovery reliability evidence" not in str(item)
    ]
    operational_warnings = (
        [] if operational_reliability["ready"]
        else list(operational_reliability["blockers"])
    )

    decision = decide_cycle(
        summary=summary,
        state_dir=state_dir,
        previous_portfolio={**previous, "open_positions_count": len(open_positions)},
        execution_cost_report_path=execution_cost_report,
        funding_summary_path=funding_summary,
        event_study_report_path=event_study_report,
        forecast_report_path=forecast_report,
    )

    forecast_data = _read_json(forecast_report) if forecast_report else {}
    candidate_forecasts = forecast_data.get("candidate_forecasts", {})
    if not isinstance(candidate_forecasts, dict):
        candidate_forecasts = {}
    execution_candidate_assets, execution_scope = _execution_candidate_scope(
        depth_dir,
        forecast_data,
        require_refresh_summary=require_candidate_refresh_summary,
    )
    decision = {**decision, "execution_shortlist": execution_scope}
    if execution_scope.get("required_summary_missing"):
        blockers = [*blockers, str(execution_scope["block_reason"])]
    # The shadow observer runs before the final model/cost/portfolio stages.
    # Remove its provisional blockers once those later stages have supplied
    # the corresponding evidence; retain concrete per-candidate failures.
    if forecast_data.get("holdout_validated") is True:
        blockers = [
            item for item in blockers
            if "matured non-overlapping 24h training and independent holdout evidence"
            not in str(item)
        ]
    if (
        forecast_data.get("holdout_validated") is True
        and forecast_data.get("candidate_forecasts")
        and depth_dir is not None
        and funding_observations is not None
    ):
        blockers = [
            item for item in blockers
            if "candidate-specific fresh-book, fee, funding-settlement, paired-fill and emergency-unwind authorization"
            not in str(item)
        ]
    execution_diagnostics: list[dict[str, Any]] = []
    opened_this_cycle = 0
    closed_this_cycle = 0
    authorizations: list[tuple[str, Any, dict[str, Any]]] = []
    cycle_already_processed = cycle_id in seen_cycle_ids
    if (
        not cycle_already_processed
        and depth_dir is not None
        and funding_observations is not None
        and forecast_data.get("holdout_validated") is True
    ):
        for asset, candidate_forecast in candidate_forecasts.items():
            if str(asset).upper() not in execution_candidate_assets:
                continue
            try:
                authorization, diagnostic = build_candidate_authorization(
                    asset=str(asset),
                    candidate_forecast=candidate_forecast,
                    forecast_report=forecast_data,
                    depth_dir=depth_dir,
                    funding_observations_path=funding_observations,
                    research_observations_path=state_dir / "research_observations.jsonl",
                    venue_balances_usdt=getattr(position_ledger, "venue_balances_usdt", None),
                    now_ms=int(now.timestamp() * 1000),
                )
                execution_diagnostics.append({**diagnostic, "authorization_status": "approved"})
                authorizations.append((str(asset).upper(), authorization, diagnostic))
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                execution_diagnostics.append({
                    "base_asset": str(asset).upper(),
                    "authorization_status": "blocked",
                    "reason": f"{type(exc).__name__}: {exc}",
                })
    authorizations.sort(
        key=lambda item: item[1].decision.expected_net_pnl_usdt,
        reverse=True,
    )

    if cycle_already_processed:
        decision = {
            **decision,
            "decision": "NO_OP",
            "reason": "cycle identifier already exists in the append-only cycle ledger; replay suppressed",
            "entry_authorized": False,
        }
    elif open_positions:
        position = open_positions[0]
        if depth_dir is None or funding_observations is None:
            unrealized_pnl = None
            equity_status = "unrealized_pnl_unavailable_fresh_books_or_funding_missing"
            decision = {
                **decision,
                "decision": "HOLD",
                "reason": "open paper position retained; fresh depth or funding evidence unavailable for a safe exit",
                "activation_blockers": ["fresh paired exit books and reconciled funding evidence are required"],
            }
        else:
            try:
                exit_plan = build_exit_plan(
                    position=position,
                    depth_dir=depth_dir,
                    funding_observations_path=funding_observations,
                    now_ms=int(now.timestamp() * 1000),
                )
                unrealized_pnl = exit_plan.net_mark_to_market_pnl_usdt
                equity_status = "net_liquidation_marked_from_fresh_paired_books_and_reconciled_funding"
                exit_risk_diagnostics = {}
                for output_key, attribute in (
                    ("gross_pair_pnl_usdt", "mark_to_market_pnl_usdt"),
                    ("net_pair_pnl_usdt", "net_mark_to_market_pnl_usdt"),
                    ("cumulative_net_costs_usdt", "cumulative_net_costs_usdt"),
                    ("combined_deployed_margin_usdt", "combined_margin_used_usdt"),
                    ("entry_execution_delay_cost_usdt", "entry_execution_delay_cost_usdt"),
                    ("realized_funding_cash_flow_usdt", "funding_cash_flow_usdt"),
                    ("rich_leg_net_pnl_usdt", "rich_leg_net_mark_to_market_pnl_usdt"),
                    ("cheap_leg_net_pnl_usdt", "cheap_leg_net_mark_to_market_pnl_usdt"),
                    ("venue_pnl_rounding_residual_usdt", "venue_pnl_rounding_residual_usdt"),
                    ("rich_leg_stop_loss_trigger_usdt", "rich_leg_stop_loss_trigger_usdt"),
                    ("cheap_leg_stop_loss_trigger_usdt", "cheap_leg_stop_loss_trigger_usdt"),
                    ("per_leg_stop_loss_limit_pct", "per_leg_stop_loss_limit_pct"),
                ):
                    value = getattr(exit_plan, attribute, None)
                    if value is not None:
                        exit_risk_diagnostics[output_key] = str(value)
                same_asset = next((item for item in authorizations if item[0] == position.symbol.upper()), None)
                # A switch is an expected-value comparison, not a comparison
                # between a new forecast and the current mark-to-market. If the
                # current position has no validated remaining-horizon forecast,
                # its hold value is unknown and switching is not authorized.
                remaining_horizon = getattr(exit_plan, "remaining_horizon_hours", None)
                same_asset_forecast = (
                    getattr(same_asset[1], "forecast", None) if same_asset else None
                )
                model_horizon = getattr(same_asset_forecast, "horizon_hours", None)
                horizon_matches = bool(
                    remaining_horizon is not None
                    and model_horizon is not None
                    and abs(Decimal(str(model_horizon)) - Decimal(str(remaining_horizon)))
                    <= Decimal("0.25")
                )
                current_hold_value = (
                    same_asset[1].decision.expected_net_pnl_usdt
                    + same_asset[1].frictions.entry_fees_usdt
                    + same_asset[1].frictions.entry_slippage_usdt
                    if same_asset and horizon_matches else None
                )
                alternatives = [item for item in authorizations if item[0] != position.symbol.upper()]
                best_alternative = alternatives[0] if alternatives else None
                should_switch = bool(
                    best_alternative
                    and current_hold_value is not None
                    and best_alternative[1].decision.expected_net_pnl_usdt
                    - exit_plan.switching_cost_usdt
                    > current_hold_value + Decimal("0.01")
                )
                switching_evaluation = {
                    "remaining_horizon_hours": str(remaining_horizon) if remaining_horizon is not None else None,
                    "validated_current_forecast_horizon_hours": model_horizon,
                    "horizon_matched": horizon_matches,
                    "current_remaining_value_usdt": str(current_hold_value) if current_hold_value is not None else None,
                    "alternative_expected_net_pnl_usdt": (
                        str(best_alternative[1].decision.expected_net_pnl_usdt)
                        if best_alternative else None
                    ),
                    "current_position_switching_cost_usdt": str(exit_plan.switching_cost_usdt),
                    "switch_authorized": should_switch,
                    "block_reason": (
                        "no horizon-matched validated forecast for the current position"
                        if same_asset and not horizon_matches
                        else "current position has no validated hold-value forecast"
                        if not same_asset
                        else None
                    ),
                }
                if exit_plan.should_exit or should_switch:
                    position_ledger.book_exit(
                        position_id=position.position_id,
                        exit_timestamp_ms=int(now.timestamp() * 1000),
                        bitget_book=exit_plan.bitget_book,
                        mexc_book=exit_plan.mexc_book,
                        bitget_clock_offset_ms=exit_plan.bitget_clock_offset_ms,
                        mexc_clock_offset_ms=exit_plan.mexc_clock_offset_ms,
                        bitget_clock_uncertainty_ms=exit_plan.bitget_clock_uncertainty_ms,
                        mexc_clock_uncertainty_ms=exit_plan.mexc_clock_uncertainty_ms,
                        rich_exit=exit_plan.rich_exit,
                        cheap_exit=exit_plan.cheap_exit,
                        now_ms=int(now.timestamp() * 1000),
                        funding_cash_flow_usdt=exit_plan.funding_cash_flow_usdt,
                        additional_costs_usdt=exit_plan.additional_costs_usdt,
                        funding_cash_flow_by_venue_usdt=exit_plan.funding_cash_flow_by_venue_usdt,
                        additional_costs_by_venue_usdt=exit_plan.additional_costs_by_venue_usdt,
                    )
                    closed_this_cycle = 1
                    switch_entry_error = None
                    if best_alternative and should_switch:
                        asset, authorization, diagnostic = best_alternative
                        new_position_id = f"{cycle_id}:{asset}"
                        known_ids = {
                            p.position_id
                            for p in (*position_ledger.open_positions, *position_ledger.closed_positions)
                        }
                        if new_position_id not in known_ids:
                            try:
                                position_ledger.book_entry(
                                    position_id=new_position_id,
                                    symbol=asset,
                                    entry_timestamp_ms=int(now.timestamp() * 1000),
                                    authorization=authorization,
                                )
                                opened_this_cycle = 1
                            except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                                switch_entry_error = f"{type(exc).__name__}: {exc}"
                        if opened_this_cycle:
                            unrealized_pnl = None
                            equity_status = "new_position_opened_marking_deferred_until_next_fresh_cycle"
                    action = "SWITCH" if opened_this_cycle else "EXIT"
                    decision = {
                        **decision,
                        "decision": action,
                        "reason": (
                            f"closed {position.symbol}: {exit_plan.reason}; "
                            f"net pair P&L before close={exit_plan.net_mark_to_market_pnl_usdt}; "
                            f"per-leg stop limit={getattr(exit_plan, 'per_leg_stop_loss_limit_pct', 'not available')}% of deployed margin"
                            + (
                                f"; alternative entry blocked after close: {switch_entry_error}"
                                if switch_entry_error else ""
                            )
                        ),
                        "exit_risk": exit_risk_diagnostics,
                        "entry_authorized": bool(opened_this_cycle),
                        "selected_asset": best_alternative[0] if opened_this_cycle and best_alternative else None,
                        "switching_evaluation": switching_evaluation,
                        "activation_blockers": list(dict.fromkeys([
                            *(
                                [f"alternative paper entry failed after closing the prior position: {switch_entry_error}"]
                                if switch_entry_error else []
                            ),
                        ])),
                    }
                    blockers = list(decision["activation_blockers"])
                else:
                    decision = {
                        **decision,
                        "decision": "HOLD",
                        "reason": (
                            f"retain {position.symbol}; cumulative net pair P&L="
                            f"{exit_plan.net_mark_to_market_pnl_usdt}; no risk trigger and no "
                            f"alternative clears the remaining-value plus switching-cost hurdle"
                            + (
                                f"; switching blocked: {switching_evaluation['block_reason']}"
                                if switching_evaluation["block_reason"] else ""
                            )
                        ),
                        "exit_risk": exit_risk_diagnostics,
                        "entry_authorized": False,
                        "switching_evaluation": switching_evaluation,
                        "activation_blockers": [],
                    }
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                unrealized_pnl = None
                equity_status = "unrealized_pnl_unavailable_exit_mark_failed_closed"
                decision = {
                    **decision,
                    "decision": "HOLD",
                    "reason": f"exit management fail-closed: {type(exc).__name__}: {exc}",
                    "entry_authorized": False,
                    "activation_blockers": [f"exit management requires reconciled evidence: {exc}"],
                }
    elif authorizations:
        asset, authorization, diagnostic = authorizations[0]
        position_id = f"{cycle_id}:{asset}"
        known_ids = {
            p.position_id
            for p in (*position_ledger.open_positions, *position_ledger.closed_positions)
        }
        entry_error = None
        if position_id not in known_ids:
            try:
                position_ledger.book_entry(
                    position_id=position_id,
                    symbol=asset,
                    entry_timestamp_ms=int(now.timestamp() * 1000),
                    authorization=authorization,
                )
                opened_this_cycle = 1
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                entry_error = f"{type(exc).__name__}: {exc}"
                execution_diagnostics.append({
                    "base_asset": asset,
                    "authorization_status": "blocked_by_ledger",
                    "reason": entry_error,
                })
        if opened_this_cycle:
            unrealized_pnl = None
            equity_status = "new_position_opened_marking_deferred_until_next_fresh_cycle"
        decision = {
            **decision,
            "decision": (
                "ENTER" if opened_this_cycle
                else "NO_TRADE" if entry_error
                else "NO_OP"
            ),
            "reason": (
                "highest expected-net candidate passed all gates and was persisted "
                "to the append-only paper ledger"
                if opened_this_cycle
                else f"paper ledger rejected the selected candidate: {entry_error}"
                if entry_error
                else "this cycle's deterministic paper position id already exists"
            ),
            "entry_authorized": bool(opened_this_cycle),
            "selected_asset": asset if opened_this_cycle else None,
            "selected_expected_net_pnl_usdt": (
                str(authorization.decision.expected_net_pnl_usdt) if opened_this_cycle else None
            ),
            "activation_blockers": (
                [f"paper ledger rejected candidate entry: {entry_error}"] if entry_error else []
            ),
        }
        blockers = list(decision["activation_blockers"])
    else:
        if execution_diagnostics:
            decision = {
                **decision,
                "reason": "no candidate cleared the complete forecast, funding, freshness, sequential-fill and net-profit gates",
                "activation_blockers": list(dict.fromkeys(
                    [*decision["activation_blockers"], *[
                        item.get("reason", "candidate authorization blocked")
                        for item in execution_diagnostics
                        if item.get("authorization_status") == "blocked"
                    ]]
                )),
            }
    blockers = list(dict.fromkeys([*blockers, *decision["activation_blockers"]]))
    open_positions = position_ledger.open_positions
    realized_pnl = float(sum(
        (closed.realized_net_pnl_usdt for closed in position_ledger.closed_positions),
        start=Decimal("0"),
    ))
    realized_equity = initial_capital + realized_pnl
    if not open_positions:
        unrealized_pnl = Decimal("0")
        equity_status = "realized_only_no_open_positions"
    marked_equity = (
        realized_equity + float(unrealized_pnl)
        if unrealized_pnl is not None else None
    )
    if marked_equity is not None:
        peak_equity = max(peak_equity, marked_equity)
        drawdown_pct = max(0.0, (peak_equity - marked_equity) / peak_equity * 100) if peak_equity > 0 else 0.0
        max_drawdown = max(max_drawdown, drawdown_pct)
    cycle = {
        "event": "paper_simulation_cycle",
        "cycle_id": cycle_id,
        "timestamp_utc": timestamp,
        "run_id": str(run_id),
        "run_attempt": str(run_attempt),
        "mode": "unified_evidence_driven_portfolio_decision",
        "portfolio_decision": decision,
        "capture_summary_present": bool(summary),
        "capture_input_present": input_present,
        "quality_pass_observations": int(counts.get("quality_pass_observations", 0) or 0),
        "unique_assets_observed": int(summary.get("unique_assets_with_quality_pass", 0) or 0),
        "diagnostic_candidate_count": len(candidates),
        "diagnostic_candidates": candidates[:20],
        "paper_entry_authorized": decision["entry_authorized"],
        "capital_contribution_usdt": capital_contribution_this_cycle,
        "capital_contribution_by_venue_usdt": {
            "bitget": capital_contribution_this_cycle / 2,
            "mexc": capital_contribution_this_cycle / 2,
        },
        "paper_positions_opened_this_cycle": opened_this_cycle,
        "paper_positions_closed_this_cycle": closed_this_cycle,
        "candidate_execution_diagnostics": execution_diagnostics,
        "decision": decision["decision"],
        "reason": decision["reason"],
        "activation_blockers": list(dict.fromkeys(str(item) for item in blockers)),
        "operational_reliability": operational_reliability,
        "operational_warnings": operational_warnings,
    }
    if cycle_id not in seen_cycle_ids:
        with ledger_path.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(cycle, sort_keys=True, separators=(",", ":")) + "\n")

    venue_balances = getattr(position_ledger, "venue_balances_usdt", None)
    reserved_margin = getattr(position_ledger, "reserved_margin_by_venue_usdt", None)
    available_margin = getattr(position_ledger, "available_margin_by_venue_usdt", None)
    portfolio = {
        "schema_version": 2,
        "updated_at_utc": timestamp,
        "last_cycle_id": cycle_id,
        "initial_capital_usdt": initial_capital,
        "original_initial_capital_usdt": original_initial_capital,
        "capital_contribution_this_cycle_usdt": capital_contribution_this_cycle,
        "cumulative_capital_contributions_usdt": cumulative_capital_contributions,
        "capital_contribution_by_venue_this_cycle_usdt": {
            "bitget": capital_contribution_this_cycle / 2,
            "mexc": capital_contribution_this_cycle / 2,
        },
        "realized_pnl_usdt": realized_pnl,
        "equity_usdt": marked_equity,
        "realized_equity_usdt": realized_equity,
        "unrealized_pnl_usdt": float(unrealized_pnl) if unrealized_pnl is not None else None,
        "equity_status": equity_status,
        "peak_equity_usdt": peak_equity,
        "max_drawdown_pct": max_drawdown,
        "open_positions_count": len(open_positions),
        "open_positions": [
            {"position_id": p.position_id, "symbol": p.symbol, "rich_venue": p.rich_venue, "entry_timestamp_ms": p.entry_timestamp_ms}
            for p in open_positions
        ],
        # This flag describes the running paper-entry evaluator, not whether
        # a position happens to be open. Per-cycle authorization remains separate.
        "strategy_entries_enabled": True,
        "strategy_entry_mode": "evidence_gated_paper_only",
        "paper_entry_authorized": decision["entry_authorized"],
        "last_decision": decision["decision"],
        "venue_cash_balances_usdt": {venue: str(value) for venue, value in venue_balances.items()} if isinstance(venue_balances, dict) else None,
        "reserved_margin_by_venue_usdt": {venue: str(value) for venue, value in reserved_margin.items()} if isinstance(reserved_margin, dict) else None,
        "available_margin_by_venue_usdt": {venue: str(value) for venue, value in available_margin.items()} if isinstance(available_margin, dict) else None,
        "accounting_status": "append_only_venue_reconciled_paper_ledger; real_orders_disabled",
        "operational_reliability": operational_reliability,
        "operational_warnings": operational_warnings,
        "activation_blockers": cycle["activation_blockers"],
    }
    portfolio["equity_curve"] = update_equity_curve(
        state_dir,
        cycle=cycle,
        portfolio=portfolio,
        initial_capital_usdt=original_initial_capital,
    )
    state_path.write_text(json.dumps(portfolio, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report = {"cycle": cycle, "portfolio": portfolio, "ledger_path": str(ledger_path), "position_ledger_path": str(position_ledger_path), "closed_position_count": len(position_ledger.closed_positions), "open_position_count": len(open_positions)}
    (state_dir / "latest_cycle_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observation-summary", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "local"))
    parser.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    parser.add_argument("--execution-cost-report", type=Path)
    parser.add_argument("--funding-summary", type=Path)
    parser.add_argument("--event-study-report", type=Path)
    parser.add_argument("--forecast-report", type=Path)
    parser.add_argument("--depth-dir", type=Path)
    parser.add_argument("--funding-observations", type=Path)
    parser.add_argument("--incremental-depth-canary-summary", type=Path)
    parser.add_argument("--require-candidate-refresh-summary", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(run_cycle(
        observation_summary=args.observation_summary,
        state_dir=args.state_dir,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        execution_cost_report=args.execution_cost_report,
        funding_summary=args.funding_summary,
        event_study_report=args.event_study_report,
        forecast_report=args.forecast_report,
        depth_dir=args.depth_dir,
        funding_observations=args.funding_observations,
        incremental_depth_canary_summary=args.incremental_depth_canary_summary,
        require_candidate_refresh_summary=args.require_candidate_refresh_summary,
    ), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
