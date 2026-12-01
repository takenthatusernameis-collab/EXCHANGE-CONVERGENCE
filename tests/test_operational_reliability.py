from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from exchange_convergence.operational_reliability import evaluate_operational_reliability


def _write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_operational_reliability_requires_multiday_capture_canary_and_persisted_state(tmp_path):
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    cycles = []
    start = now - timedelta(hours=47)
    for index in range(24):
        stamp = start + timedelta(hours=2 * index)
        cycles.append({
            "cycle_id": f"run-{index}:1",
            "timestamp_utc": stamp.isoformat(),
            "capture_input_present": True,
            "quality_pass_observations": 500,
        })
    state = tmp_path / "state"
    state.mkdir()
    _write(state / "paper_cycle_events.jsonl", cycles)
    canaries = []
    for index in range(12):
        stamp = now - timedelta(hours=47) + timedelta(hours=4 * index)
        canaries.append({
            "cycle_id": f"canary-{index}:1",
            "completed_at_ms": int(stamp.timestamp() * 1000),
            "protocol_canary_pass": True,
            "synthetic_gap_recovery_pass": True,
            "mexc_depth_commit_recovery_events": 0,
        })
    _write(state / "incremental_depth_canary_history.jsonl", canaries)
    summary = tmp_path / "canary.json"
    summary.write_text(json.dumps({
        "completed_at_utc_ms": now_ms,
        "protocol_canary_pass": True,
        "synthetic_gap_recovery_self_test": {"passed": True},
        "mexc": {"depth_commit_recovery_events": 1, "updates": 30},
        "bitget": {"updates": 30},
    }), encoding="utf-8")

    report = evaluate_operational_reliability(
        state_dir=state,
        previous_portfolio={"last_cycle_id": cycles[-1]["cycle_id"]},
        canary_summary_path=summary,
        run_id="current",
        run_attempt="1",
        now=now,
    )

    assert report["ready"] is True
    assert report["capture_cycles"] == 24
    assert report["capture_days"] == 3
    assert report["state_persistence_confirmed"] is True
    assert report["canary_runs"] == 13
    assert report["observed_mexc_gap_recovery_events"] == 1


def test_operational_reliability_is_idempotent_and_fails_closed_without_state_persistence(tmp_path):
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    summary = tmp_path / "canary.json"
    summary.write_text(json.dumps({
        "completed_at_utc_ms": int(now.timestamp() * 1000),
        "protocol_canary_pass": True,
    }), encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()

    first = evaluate_operational_reliability(
        state_dir=state,
        previous_portfolio={},
        canary_summary_path=summary,
        run_id="same",
        run_attempt="1",
        now=now,
    )
    second = evaluate_operational_reliability(
        state_dir=state,
        previous_portfolio={},
        canary_summary_path=summary,
        run_id="same",
        run_attempt="1",
        now=now,
    )

    rows = (state / "incremental_depth_canary_history.jsonl").read_text().splitlines()
    assert len(rows) == 1
    assert first["ready"] is False
    assert second["ready"] is False
    assert "paper-state persistence" in " ".join(second["blockers"])



def test_legacy_canary_without_synthetic_self_test_is_not_counted_as_failure(tmp_path):
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    legacy_stamp = int((now - timedelta(days=1)).timestamp() * 1000)
    state = tmp_path / "state"
    state.mkdir()
    _write(state / "incremental_depth_canary_history.jsonl", [{
        "cycle_id": "legacy:1",
        "completed_at_ms": legacy_stamp,
        "protocol_canary_pass": True,
    }])
    summary = tmp_path / "canary.json"
    summary.write_text(json.dumps({
        "completed_at_utc_ms": int(now.timestamp() * 1000),
        "protocol_canary_pass": True,
        "synthetic_gap_recovery_self_test": {"passed": True},
        "mexc": {"depth_commit_recovery_events": 1, "updates": 30},
        "bitget": {"updates": 30},
    }), encoding="utf-8")

    report = evaluate_operational_reliability(
        state_dir=state,
        previous_portfolio={},
        canary_summary_path=summary,
        run_id="current",
        run_attempt="1",
        now=now,
    )

    assert report["canary_runs"] == 1
    assert report["canary_successes"] == 1
    assert report["canary_success_rate"] == 1.0
    assert report["canary_days"] == 1
