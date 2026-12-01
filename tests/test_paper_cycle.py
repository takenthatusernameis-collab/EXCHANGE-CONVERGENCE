from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from exchange_convergence.paper_cycle import run_cycle


def test_cycle_records_observation_but_never_authorizes_entry(tmp_path: Path) -> None:
    summary = tmp_path / "shadow_summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {"quality_pass_observations": 123},
        "unique_assets_with_quality_pass": 42,
        "diagnostic_ranked_candidates": [{"base_asset": "BTC"}],
        "activation_blockers": ["independent holdout not complete"],
        "strategy_entries_enabled": False,
    }), encoding="utf-8")
    report = run_cycle(
        observation_summary=summary,
        state_dir=tmp_path / "state",
        run_id="100",
        now=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    assert report["cycle"]["quality_pass_observations"] == 123
    assert report["cycle"]["diagnostic_candidate_count"] == 1
    assert report["cycle"]["paper_entry_authorized"] is False
    assert report["portfolio"]["initial_capital_usdt"] == 10.0
    assert report["portfolio"]["equity_usdt"] == 10.0
    assert report["portfolio"]["strategy_entries_enabled"] is False


def test_cycle_is_idempotent_for_workflow_rerun(tmp_path: Path) -> None:
    summary = tmp_path / "shadow_summary.json"
    summary.write_text(json.dumps({"input_present": True, "counts": {}}), encoding="utf-8")
    state = tmp_path / "state"
    kwargs = {
        "observation_summary": summary,
        "state_dir": state,
        "run_id": "101",
        "run_attempt": "1",
        "now": datetime(2026, 12, 1, tzinfo=timezone.utc),
    }
    run_cycle(**kwargs)
    run_cycle(**kwargs)
    lines = (state / "paper_cycle_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1


def test_missing_capture_fails_closed_and_preserves_equity(tmp_path: Path) -> None:
    state = tmp_path / "state"
    report = run_cycle(
        observation_summary=tmp_path / "missing.json",
        state_dir=state,
        run_id="102",
    )
    assert report["cycle"]["capture_input_present"] is False
    assert report["cycle"]["paper_entry_authorized"] is False
    assert report["portfolio"]["equity_usdt"] == 10.0
    assert "current paired capture input missing" in report["cycle"]["activation_blockers"]
