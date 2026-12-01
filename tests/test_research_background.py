from __future__ import annotations

import json
from pathlib import Path

from exchange_convergence.research_background import append_observations, build_report


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def test_append_observations_is_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "shadow.jsonl"
    row = {
        "base_asset": "BTC",
        "observed_at_ms": 1000,
        "signed_spread_100_ln": "1.5",
        "quality_pass": True,
    }
    _write_rows(source, [row, row])
    state = tmp_path / "state"
    assert append_observations(source, state) == 1
    assert append_observations(source, state) == 0
    assert len((state / "research_observations.jsonl").read_text().splitlines()) == 1


def test_event_study_counts_only_matured_forward_observations(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    horizon = 60 * 60 * 1000
    _write_rows(source, [
        {"base_asset": "BTC", "observed_at_ms": 1000, "signed_spread_100_ln": "2", "quality_pass": True},
        {"base_asset": "BTC", "observed_at_ms": 1000 + horizon, "signed_spread_100_ln": "1", "quality_pass": True},
        {"base_asset": "ETH", "observed_at_ms": 1000, "signed_spread_100_ln": "3", "quality_pass": True},
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 1
    assert report["horizons"]["1h"]["convergence_fraction_descriptive"] == 1.0
    assert report["paper_entry_authorized"] is False
    assert report["holdout_validated"] is False


def test_event_study_does_not_count_quality_rejected_rows(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    _write_rows(source, [
        {"base_asset": "BTC", "observed_at_ms": 1000, "signed_spread_100_ln": "2", "quality_pass": False},
        {"base_asset": "BTC", "observed_at_ms": 1000 + 60 * 60 * 1000, "signed_spread_100_ln": "1", "quality_pass": True},
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 0


def test_event_study_excludes_delayed_observation_outside_horizon_window(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    one_hour = 60 * 60 * 1000
    _write_rows(source, [
        {"base_asset": "BTC", "observed_at_ms": 1000, "signed_spread_100_ln": "2", "quality_pass": True},
        {"base_asset": "BTC", "observed_at_ms": 1000 + one_hour + 10 * 60 * 1000, "signed_spread_100_ln": "1", "quality_pass": True},
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 0
