from __future__ import annotations

import csv
import gzip
import json

from exchange_convergence.compact_capture_artifact import compact_capture_artifact


def test_compact_capture_writes_one_final_record_per_asset_and_preserves_summary(tmp_path):
    source = tmp_path / "source"
    output = tmp_path / "compact"
    source.mkdir()
    summary = {
        "github_run_id": "123",
        "github_sha": "abc123",
        "started_at_utc_ms": 1000,
        "completed_at_utc_ms": 2000,
        "duration_seconds_requested": 600,
        "recovery_grace_seconds": 120,
        "universe": {"selected_for_capture": 2, "common_intersection_full": 2},
        "operational_pass": False,
        "operational_gate": {"mexc_books_valid_at_completion": False},
    }
    (source / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (source / "per_symbol_status.json").write_text(json.dumps([
        {
            "base_asset": "AAA",
            "bitget_symbol": "AAAUSDT",
            "mexc_symbol": "AAA_USDT",
            "bitget_valid": True,
            "mexc_valid": True,
            "bitget_age_ms_at_completion": 100,
            "mexc_age_ms_at_completion": 150,
            "final_pair_quality_pass": True,
            "final_pair_quality_failures": [],
            "final_source_timestamp_skew_ms": 20,
        },
        {
            "base_asset": "BBB",
            "bitget_symbol": "BBBUSDT",
            "mexc_symbol": "BBB_USDT",
            "bitget_valid": True,
            "mexc_valid": False,
            "mexc_reason": "reconnect",
            "final_pair_quality_pass": False,
            "final_pair_quality_failures": ["mexc_book_unavailable"],
        },
    ]), encoding="utf-8")
    observations = [
        {
            "base_asset": "AAA",
            "bitget_symbol": "AAAUSDT",
            "mexc_symbol": "AAA_USDT",
            "observation_type": "scheduled",
            "quality_pass": True,
            "bitget": {"valid": True, "mid": "10"},
            "mexc": {"valid": True, "mid": "10"},
        },
        {
            "base_asset": "AAA",
            "bitget_symbol": "AAAUSDT",
            "mexc_symbol": "AAA_USDT",
            "observation_type": "run_final_acceptance",
            "quality_pass": True,
            "quality_failures": [],
            "source_timestamp_skew_ms": 20,
            "bitget": {"valid": True, "mid": "11", "age_ms": 10},
            "mexc": {"valid": True, "mid": "11", "age_ms": 20},
        },
        {
            "base_asset": "BBB",
            "bitget_symbol": "BBBUSDT",
            "mexc_symbol": "BBB_USDT",
            "observation_type": "run_final_acceptance",
            "quality_pass": False,
            "quality_failures": ["mexc_book_unavailable"],
            "bitget": {"valid": True, "mid": "20"},
            "mexc": {"valid": False},
        },
    ]
    with gzip.open(source / "paired_observations.jsonl.gz", "wt", encoding="utf-8") as handle:
        for row in observations:
            handle.write(json.dumps(row) + "\n")

    manifest = compact_capture_artifact(source, output)

    assert manifest["expected_symbols"] == 2
    assert manifest["rows_written"] == 2
    assert manifest["rows_with_final_acceptance_sample"] == 2
    assert manifest["rows_with_final_acceptance_quality_pass"] == 1
    assert manifest["final_sample_quality_pass_rate"] == 0.5
    assert manifest["final_sample_data_quality_pass"] is False
    assert manifest["final_sample_quality_rejection_reasons"] == {"mexc_book_unavailable": 1}
    assert "does not assert" in manifest["operational_pass_semantics"]
    assert manifest["operational_pass"] is False
    with gzip.open(output / "research_sample.csv.gz", "rt", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["base_asset"] for row in rows] == ["AAA", "BBB"]
    assert rows[0]["sample_source"] == "run_final_acceptance"
    assert rows[0]["bitget_mid"] == "11"
    assert rows[0]["mexc_mid"] == "11"
    assert rows[0]["final_pair_quality_pass"] == "True"
    assert rows[1]["mexc_valid"] == "False"
    assert rows[1]["mexc_reason"] == "reconnect"
    with gzip.open(output / "summary.json.gz", "rt", encoding="utf-8") as handle:
        archived = json.load(handle)
    assert archived["operational_gate"]["mexc_books_valid_at_completion"] is False


def test_compact_capture_preserves_failure_when_capture_did_not_write_summary(tmp_path):
    source = tmp_path / "source"
    output = tmp_path / "compact"
    source.mkdir()
    failure = {"error_type": "RuntimeError", "error": "inventory unavailable"}
    (source / "run_failed.json").write_text(json.dumps(failure), encoding="utf-8")

    manifest = compact_capture_artifact(source, output)

    assert manifest["operational_pass"] is False
    assert manifest["rows_written"] == 0
    with gzip.open(output / "summary.json.gz", "rt", encoding="utf-8") as handle:
        archived = json.load(handle)
    assert archived["capture_failure"]["error"] == "inventory unavailable"
