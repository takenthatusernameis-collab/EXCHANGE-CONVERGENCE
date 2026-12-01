from __future__ import annotations

import json
import math
from pathlib import Path

from exchange_convergence.research_background import append_observations, build_report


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
    assert append_observations(source, state) == 1
    assert append_observations(source, state) == 0
    assert len((state / "research_observations.jsonl").read_text().splitlines()) == 1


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
