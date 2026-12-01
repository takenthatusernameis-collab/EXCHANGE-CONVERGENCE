"""Scheduled, fail-closed paper-simulation cycle and durable portfolio heartbeat.

This action runner consumes the current run's shadow-observation summary. It
records every cycle and portfolio heartbeat, but cannot create fills or bypass
the independently validated forecast/execution authorization pipeline.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


INITIAL_CAPITAL_USDT = 10.0


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def run_cycle(
    *,
    observation_summary: Path,
    state_dir: Path,
    run_id: str,
    run_attempt: str = "1",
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
    elif not input_present:
        blockers = [*blockers, "current paired capture input missing"]

    # Do not infer authorization from a spread ranking or from data availability.
    authorization_present = summary.get("strategy_entries_enabled") is True
    paper_entries_authorized = False
    if authorization_present:
        # A future strategy runner must supply a separately validated,
        # cryptographically identified authorization object. This observer
        # summary does not contain one and therefore cannot authorize entries.
        blockers = [*blockers, "validated entry authorization object not supplied"]

    state_path = state_dir / "portfolio_state.json"
    ledger_path = state_dir / "paper_cycle_events.jsonl"
    previous = _read_json(state_path)
    initial_capital = float(previous.get("initial_capital_usdt", INITIAL_CAPITAL_USDT))
    realized_pnl = float(previous.get("realized_pnl_usdt", 0.0))
    equity = float(previous.get("equity_usdt", initial_capital + realized_pnl))
    peak_equity = max(float(previous.get("peak_equity_usdt", initial_capital)), equity)
    max_drawdown = float(previous.get("max_drawdown_pct", 0.0))
    seen_cycle_ids: set[str] = set()
    if ledger_path.exists():
        with ledger_path.open(encoding="utf-8") as ledger:
            for line in ledger:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("cycle_id"):
                    seen_cycle_ids.add(str(row["cycle_id"]))

    cycle = {
        "event": "paper_simulation_cycle",
        "cycle_id": cycle_id,
        "timestamp_utc": timestamp,
        "run_id": str(run_id),
        "run_attempt": str(run_attempt),
        "mode": "live_observation_and_portfolio_heartbeat",
        "capture_summary_present": bool(summary),
        "capture_input_present": input_present,
        "quality_pass_observations": int(counts.get("quality_pass_observations", 0) or 0),
        "unique_assets_observed": int(summary.get("unique_assets_with_quality_pass", 0) or 0),
        "diagnostic_candidate_count": len(candidates),
        "diagnostic_candidates": candidates[:20],
        "paper_entry_authorized": paper_entries_authorized,
        "paper_positions_opened_this_cycle": 0,
        "reason": (
            "no validated convergence forecast, executable paired-fill model, "
            "and authorization object supplied to the action runner"
        ),
        "activation_blockers": list(dict.fromkeys(str(item) for item in blockers)),
    }
    if cycle_id not in seen_cycle_ids:
        with ledger_path.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(cycle, sort_keys=True, separators=(",", ":")) + "\n")

    portfolio = {
        "schema_version": 1,
        "updated_at_utc": timestamp,
        "last_cycle_id": cycle_id,
        "initial_capital_usdt": initial_capital,
        "realized_pnl_usdt": realized_pnl,
        "equity_usdt": equity,
        "peak_equity_usdt": peak_equity,
        "max_drawdown_pct": max_drawdown,
        "open_positions_count": int(previous.get("open_positions_count", 0) or 0),
        "strategy_entries_enabled": False,
        "paper_entry_authorized": False,
        "accounting_status": "heartbeat_only_no_authorized_fills",
        "activation_blockers": cycle["activation_blockers"],
    }
    state_path.write_text(json.dumps(portfolio, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report = {"cycle": cycle, "portfolio": portfolio, "ledger_path": str(ledger_path)}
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
    args = parser.parse_args(argv)
    print(json.dumps(run_cycle(
        observation_summary=args.observation_summary,
        state_dir=args.state_dir,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
    ), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
