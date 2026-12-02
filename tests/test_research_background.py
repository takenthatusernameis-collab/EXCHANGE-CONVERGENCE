from __future__ import annotations

import json
import math
from pathlib import Path

from exchange_convergence.research_background import (
    append_observations,
    build_report,
    merge_execution_risk_observations,
)


def _observation(asset, stamp, spread, *, quality=True):
    return {
        "base_asset": asset,
        "observed_at_ms": stamp,
        "signed_spread_100_ln": str(spread),
        "bitget_mid": str(math.exp(float(spread) / 100)),
        "mexc_mid": "1",
        "bitget_book_age_ms": 1000,
        "mexc_book_age_ms": 1200,
        "source_timestamp_skew_ms": 500,
        "quality_pass": quality,
    }


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def test_append_observations_is_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "shadow.jsonl"
    row = _observation("BTC", 1000, 1.5)
    _write_rows(source, [row, row])
    state = tmp_path / "state"
    assert append_observations(source, state, now_ms=1000) == 1
    assert append_observations(source, state, now_ms=1000) == 0
    assert len((state / "research_observations.jsonl").read_text().splitlines()) == 1
    assert len((state / "recent_execution_risk_observations.jsonl").read_text().splitlines()) == 1


def test_event_study_counts_only_matured_forward_observations(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    horizon = 60 * 60 * 1000
    _write_rows(source, [
        _observation("BTC", 1000, 2),
        _observation("BTC", 1000 + horizon, 1),
        _observation("ETH", 1000, 3),
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 1
    assert report["horizons"]["1h"]["convergence_fraction_descriptive"] == 1.0
    assert report["paper_entry_authorized"] is False
    assert report["holdout_validated"] is False


def test_event_study_does_not_count_quality_rejected_rows(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    _write_rows(source, [
        _observation("BTC", 1000, 2, quality=False),
        _observation("BTC", 1000 + 60 * 60 * 1000, 1),
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 0


def test_event_study_excludes_delayed_observation_outside_horizon_window(tmp_path: Path) -> None:
    source = tmp_path / "observations.jsonl"
    one_hour = 60 * 60 * 1000
    _write_rows(source, [
        _observation("BTC", 1000, 2),
        _observation("BTC", 1000 + one_hour + 10 * 60 * 1000, 1),
    ])
    report = build_report(source, tmp_path / "report.json")
    assert report["horizons"]["1h"]["matured_observations"] == 0



def test_append_observations_compacts_to_latest_sample_per_asset_hour(tmp_path: Path) -> None:
    source = tmp_path / "shadow.jsonl"
    _write_rows(source, [
        _observation("BTC", 1_000, 1.0),
        _observation("BTC", 2_000, 1.1),
        _observation("ETH", 3_000, -0.5),
    ])
    state = tmp_path / "state"
    assert append_observations(source, state, now_ms=3_000) == 2
    rows = [
        json.loads(line)
        for line in (state / "research_observations.jsonl").read_text().splitlines()
    ]
    assert len(rows) == 2
    btc = next(row for row in rows if row["base_asset"] == "BTC")
    assert btc["observed_at_ms"] == 2_000
    risk_rows = (state / "recent_execution_risk_observations.jsonl").read_text().splitlines()
    assert len(risk_rows) == 3
    assert append_observations(source, state, now_ms=3_000) == 0


def test_append_observations_prunes_expired_live_cache_rows(tmp_path: Path) -> None:
    source = tmp_path / "shadow.jsonl"
    now = 20 * 86_400_000
    _write_rows(source, [
        _observation("OLD", now - 17 * 86_400_000, 1.0),
        _observation("BTC", now, 0.5),
    ])
    state = tmp_path / "state"
    assert append_observations(source, state, now_ms=now, retention_days=16) == 1
    rows = [
        json.loads(line)
        for line in (state / "research_observations.jsonl").read_text().splitlines()
    ]
    assert [row["base_asset"] for row in rows] == ["BTC"]
    risk_rows = [
        json.loads(line)
        for line in (state / "recent_execution_risk_observations.jsonl").read_text().splitlines()
    ]
    assert [row["base_asset"] for row in risk_rows] == ["BTC"]



def test_execution_risk_tape_retains_enough_one_minute_history_for_calibration(tmp_path: Path) -> None:
    source = tmp_path / "shadow.jsonl"
    now = 100 * 60 * 60 * 1000
    retained = _observation("BTC", now - 24 * 60 * 60 * 1000, 0.4)
    incoming = _observation("BTC", now, 0.5)
    _write_rows(source, [incoming])
    state = tmp_path / "state"
    state.mkdir()
    _write_rows(state / "recent_execution_risk_observations.jsonl", [retained])

    append_observations(source, state, now_ms=now)

    risk_rows = [
        json.loads(line)
        for line in (state / "recent_execution_risk_observations.jsonl").read_text().splitlines()
    ]
    assert {row["observed_at_ms"] for row in risk_rows} == {
        retained["observed_at_ms"], incoming["observed_at_ms"],
    }



def test_merge_risk_only_stream_is_deduplicated_and_does_not_change_forecast_features(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    now = 5_000_000_000
    retained = _observation("EVAA", now - 60_000, -0.5)
    expired = _observation("EVAA", now - 49 * 60 * 60 * 1000, -0.4)
    _write_rows(state / "recent_execution_risk_observations.jsonl", [retained, expired])
    source = tmp_path / "risk-only.jsonl"
    fresh = _observation("EVAA", now, -0.6)
    _write_rows(source, [fresh, fresh])

    result = merge_execution_risk_observations(
        source, state, now_ms=now, retention_hours=48,
    )

    rows = [
        json.loads(line)
        for line in (state / "recent_execution_risk_observations.jsonl").read_text().splitlines()
    ]
    assert result["added"] == 1
    assert {row["observed_at_ms"] for row in rows} == {
        retained["observed_at_ms"], fresh["observed_at_ms"],
    }
    assert not (state / "research_observations.jsonl").exists()
