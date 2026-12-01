import gzip
import json
from pathlib import Path

from exchange_convergence.shadow_observer import observe


def row(asset="BTC", *, quality=True, bmid="101", mmid="100", age=1000, skew=500, stamp=1_700_000_000_000):
    return {
        "observed_at_ms": stamp,
        "base_asset": asset,
        "bitget_symbol": asset + "USDT",
        "mexc_symbol": asset + "_USDT",
        "quality_pass": quality,
        "source_timestamp_skew_ms": skew,
        "bitget": {"valid": True, "mid": bmid, "age_ms": age},
        "mexc": {"valid": True, "mid": mmid, "age_ms": age},
    }


def write_rows(path: Path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for item in rows:
            handle.write(json.dumps(item) + "\n")


def read_jsonl(path: Path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_shadow_observer_records_spread_without_authorizing_entries(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    write_rows(source, [row(), row("ETH", bmid="99", mmid="100")])
    summary = observe(source, tmp_path / "out")
    assert summary["capture_input_status"] == "read_ok"
    assert summary["counts"]["quality_pass_observations"] == 2
    assert summary["unique_assets_with_quality_pass"] == 2
    assert summary["strategy_entries_enabled"] is False
    assert summary["paper_positions_opened"] == 0
    events = read_jsonl(tmp_path / "out" / "shadow_observations.jsonl")
    assert len(events) == 2
    assert events[0]["rich_venue"] == "bitget"
    assert events[1]["rich_venue"] == "mexc"
    assert all(event["paper_entry_authorized"] is False for event in events)


def test_shadow_observer_rejects_bad_quality_stale_and_skewed_books(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    write_rows(source, [
        row("A", quality=False),
        row("B", age=15_001),
        row("C", skew=10_001),
    ])
    summary = observe(source, tmp_path / "out")
    assert summary["counts"]["upstream_quality_rejected"] == 1
    assert summary["counts"]["book_age_above_research_limit"] == 1
    assert summary["counts"]["cross_venue_source_skew_above_research_limit"] == 1
    assert summary["unique_assets_with_quality_pass"] == 0


def test_shadow_observer_quarantines_cross_sectional_spread_outlier(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    rows = [row(f"ASSET{i}", bmid="100.1", mmid="100") for i in range(39)]
    rows.append(row("ACE", bmid="113.7", mmid="100"))
    write_rows(source, rows)
    summary = observe(source, tmp_path / "out")
    accepted = read_jsonl(tmp_path / "out" / "shadow_observations.jsonl")
    rejected = read_jsonl(tmp_path / "out" / "quality_rejections.jsonl")
    assert len(accepted) == 39
    assert summary["counts"]["cross_sectional_spread_outlier_quarantined"] == 1
    assert rejected[0]["base_asset"] == "ACE"
    assert rejected[0]["reason"] == "cross_sectional_spread_outlier_review_required"


def test_shadow_observer_quarantines_price_scale_anomaly(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    write_rows(source, [row("CAT", bmid="579", mmid="0.0000014")])
    summary = observe(source, tmp_path / "out")
    assert summary["unique_assets_with_quality_pass"] == 0
    rejected = read_jsonl(tmp_path / "out" / "quality_rejections.jsonl")
    assert rejected[0]["reason"] == "contract_identity_or_price_scale_anomaly"


def test_shadow_observer_missing_capture_is_explicit_and_fail_closed(tmp_path):
    summary = observe(tmp_path / "missing.gz", tmp_path / "out")
    assert summary["input_present"] is False
    assert summary["counts"]["capture_input_missing"] == 1
    assert summary["paper_positions_opened"] == 0



def test_shadow_observer_corrupt_gzip_fails_closed_with_auditable_error(tmp_path):
    source = tmp_path / "corrupt.jsonl.gz"
    source.write_bytes(b"not-a-gzip-stream")
    summary = observe(source, tmp_path / "out")
    assert summary["capture_input_status"] == "read_error"
    assert summary["capture_input_error"]
    assert summary["counts"]["capture_input_error"] == 1
    assert summary["unique_assets_with_quality_pass"] == 0
    assert summary["paper_positions_opened"] == 0
    rejected = read_jsonl(tmp_path / "out" / "quality_rejections.jsonl")
    assert rejected[0]["reason"] == "capture_input_read_error"


def test_shadow_observer_truncated_jsonl_fails_closed_without_partial_promotion(tmp_path):
    source = tmp_path / "truncated.jsonl.gz"
    source.write_bytes(gzip.compress(b'{"observation_type":"paired_market_observation"}\n{"broken":'))
    summary = observe(source, tmp_path / "out")
    assert summary["capture_input_status"] == "read_error"
    assert summary["counts"]["capture_input_error"] == 1
    assert summary["unique_assets_with_quality_pass"] == 0
    assert read_jsonl(tmp_path / "out" / "shadow_observations.jsonl") == []
