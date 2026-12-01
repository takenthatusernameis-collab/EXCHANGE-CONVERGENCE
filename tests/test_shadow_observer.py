import gzip
import json
from pathlib import Path

from exchange_convergence.shadow_observer import observe


def row(asset="BTC", *, quality=True, bmid="101", mmid="100", age=1000, skew=500):
    return {
        "observed_at_ms": 1_700_000_000_000,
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


def test_shadow_observer_records_spread_without_authorizing_entries(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    write_rows(source, [row(), row("ETH", bmid="99", mmid="100")])
    summary = observe(source, tmp_path / "out")
    assert summary["counts"]["quality_pass_observations"] == 2
    assert summary["unique_assets_with_quality_pass"] == 2
    assert summary["strategy_entries_enabled"] is False
    assert summary["paper_positions_opened"] == 0
    events = [
        json.loads(line)
        for line in (tmp_path / "out" / "shadow_observations.jsonl").read_text().splitlines()
    ]
    assert len(events) == 2
    assert events[0]["rich_venue"] == "bitget"
    assert events[1]["rich_venue"] == "mexc"
    assert all(event["paper_entry_authorized"] is False for event in events)


def test_shadow_observer_rejects_bad_quality_and_stale_books(tmp_path):
    source = tmp_path / "paired_observations.jsonl.gz"
    stale = row("X", age=120_001)
    write_rows(source, [row("A", quality=False), stale])
    summary = observe(source, tmp_path / "out")
    assert summary["counts"]["quality_rejected"] == 1
    assert summary["counts"]["malformed_or_stale"] == 1
    assert summary["unique_assets_with_quality_pass"] == 0


def test_shadow_observer_missing_capture_is_explicit_and_fail_closed(tmp_path):
    summary = observe(tmp_path / "missing.gz", tmp_path / "out")
    assert summary["input_present"] is False
    assert summary["counts"]["capture_input_missing"] == 1
    assert summary["paper_positions_opened"] == 0
