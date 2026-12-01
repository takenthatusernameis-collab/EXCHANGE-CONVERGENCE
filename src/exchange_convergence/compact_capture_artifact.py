"""Build a compact, long-retention evidence artifact from an incremental capture run."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

CSV_FIELDS = [
    "run_id", "source_sha", "started_at_utc_ms", "completed_at_utc_ms",
    "duration_seconds_requested", "recovery_grace_seconds", "expected_common_symbols",
    "selected_symbols", "base_asset", "bitget_symbol", "mexc_symbol", "sample_source",
    "sample_missing", "quality_pass", "quality_failures_json", "source_timestamp_skew_ms",
    "clock_calibration_uncertainty_ms", "bitget_valid", "bitget_best_bid", "bitget_best_ask",
    "bitget_mid", "bitget_exchange_timestamp_ms", "bitget_received_timestamp_ms",
    "bitget_age_ms_at_sample", "bitget_last_sequence", "bitget_updates_applied",
    "mexc_valid", "mexc_best_bid", "mexc_best_ask", "mexc_mid", "mexc_exchange_timestamp_ms",
    "mexc_received_timestamp_ms", "mexc_age_ms_at_sample", "mexc_last_version",
    "mexc_updates_applied", "bitget_age_ms_at_completion", "bitget_fresh_at_completion",
    "bitget_sequence", "bitget_updates", "bitget_reason", "mexc_age_ms_at_completion",
    "mexc_fresh_at_completion", "mexc_version", "mexc_updates", "mexc_reason",
    "final_pair_quality_pass", "final_pair_quality_failures_json",
    "final_source_timestamp_skew_ms",
]


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _json_text(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True) if value is not None else ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compact_capture_artifact(input_dir: Path, output_dir: Path) -> dict[str, Any]:
    """Write one final paired record per symbol plus the complete run summary."""
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = input_dir / "summary.json"
    failure_path = input_dir / "run_failed.json"
    status_path = input_dir / "per_symbol_status.json"
    observations_path = input_dir / "paired_observations.jsonl.gz"
    started_path = input_dir / "run_started.json"

    summary: dict[str, Any] = _read_json(summary_path) if summary_path.exists() else {}
    failure: dict[str, Any] = _read_json(failure_path) if failure_path.exists() else {}
    started: dict[str, Any] = _read_json(started_path) if started_path.exists() else {}
    status_rows: list[dict[str, Any]] = _read_json(status_path) if status_path.exists() else []
    if not isinstance(status_rows, list):
        raise ValueError("per_symbol_status.json must contain a JSON array")

    final_by_asset: dict[str, dict[str, Any]] = {}
    last_by_asset: dict[str, dict[str, Any]] = {}
    if observations_path.exists():
        with gzip.open(observations_path, "rt", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid paired-observation JSON on line {line_number}") from exc
                if not isinstance(row, dict):
                    continue
                asset = str(row.get("base_asset") or "").strip()
                if not asset:
                    continue
                last_by_asset[asset] = row
                if row.get("observation_type") == "run_final_acceptance":
                    final_by_asset[asset] = row

    status_by_asset = {
        str(row.get("base_asset")): row
        for row in status_rows
        if isinstance(row, dict) and row.get("base_asset")
    }
    assets = sorted(set(status_by_asset) | set(final_by_asset) | set(last_by_asset))
    expected = int((summary.get("universe") or {}).get("selected_for_capture", len(assets)))
    run_id = summary.get("github_run_id") or started.get("github_run_id")
    source_sha = summary.get("github_sha") or started.get("github_sha")
    started_at = summary.get("started_at_utc_ms") or started.get("started_at_utc_ms")

    csv_path = output_dir / "research_sample.csv.gz"
    with gzip.open(csv_path, "wt", encoding="utf-8", newline="", compresslevel=9) as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for asset in assets:
            status = status_by_asset.get(asset, {})
            sample = final_by_asset.get(asset)
            sample_source = "run_final_acceptance"
            if sample is None:
                sample = last_by_asset.get(asset)
                sample_source = "last_available_observation"
            if sample is None:
                sample = {}
                sample_source = "missing"
            bitget = sample.get("bitget") or {}
            mexc = sample.get("mexc") or {}
            writer.writerow({
                "run_id": run_id,
                "source_sha": source_sha,
                "started_at_utc_ms": started_at,
                "completed_at_utc_ms": summary.get("completed_at_utc_ms"),
                "duration_seconds_requested": summary.get("duration_seconds_requested"),
                "recovery_grace_seconds": summary.get("recovery_grace_seconds"),
                "expected_common_symbols": expected,
                "selected_symbols": (summary.get("universe") or {}).get("selected_for_capture"),
                "base_asset": asset,
                "bitget_symbol": status.get("bitget_symbol") or sample.get("bitget_symbol"),
                "mexc_symbol": status.get("mexc_symbol") or sample.get("mexc_symbol"),
                "sample_source": sample_source,
                "sample_missing": sample_source == "missing",
                "quality_pass": sample.get("quality_pass"),
                "quality_failures_json": _json_text(sample.get("quality_failures")),
                "source_timestamp_skew_ms": sample.get("source_timestamp_skew_ms"),
                "clock_calibration_uncertainty_ms": sample.get("clock_calibration_uncertainty_ms"),
                "bitget_valid": bitget.get("valid", status.get("bitget_valid")),
                "bitget_best_bid": bitget.get("best_bid"),
                "bitget_best_ask": bitget.get("best_ask"),
                "bitget_mid": bitget.get("mid"),
                "bitget_exchange_timestamp_ms": bitget.get("exchange_timestamp_ms"),
                "bitget_received_timestamp_ms": bitget.get("received_timestamp_ms"),
                "bitget_age_ms_at_sample": bitget.get("age_ms"),
                "bitget_last_sequence": bitget.get("last_sequence"),
                "bitget_updates_applied": bitget.get("updates_applied"),
                "mexc_valid": mexc.get("valid", status.get("mexc_valid")),
                "mexc_best_bid": mexc.get("best_bid"),
                "mexc_best_ask": mexc.get("best_ask"),
                "mexc_mid": mexc.get("mid"),
                "mexc_exchange_timestamp_ms": mexc.get("exchange_timestamp_ms"),
                "mexc_received_timestamp_ms": mexc.get("received_timestamp_ms"),
                "mexc_age_ms_at_sample": mexc.get("age_ms"),
                "mexc_last_version": mexc.get("last_version"),
                "mexc_updates_applied": mexc.get("updates_applied"),
                "bitget_age_ms_at_completion": status.get("bitget_age_ms_at_completion"),
                "bitget_fresh_at_completion": status.get("bitget_fresh_at_completion"),
                "bitget_sequence": status.get("bitget_sequence"),
                "bitget_updates": status.get("bitget_updates"),
                "bitget_reason": status.get("bitget_reason"),
                "mexc_age_ms_at_completion": status.get("mexc_age_ms_at_completion"),
                "mexc_fresh_at_completion": status.get("mexc_fresh_at_completion"),
                "mexc_version": status.get("mexc_version"),
                "mexc_updates": status.get("mexc_updates"),
                "mexc_reason": status.get("mexc_reason"),
                "final_pair_quality_pass": status.get("final_pair_quality_pass"),
                "final_pair_quality_failures_json": _json_text(
                    status.get("final_pair_quality_failures")
                ),
                "final_source_timestamp_skew_ms": status.get("final_source_timestamp_skew_ms"),
            })

    archived_summary = summary or {
        "capture_failure": failure,
        "run_started": started,
        "operational_pass": False,
    }
    summary_gz = output_dir / "summary.json.gz"
    with gzip.open(summary_gz, "wt", encoding="utf-8", compresslevel=9) as handle:
        json.dump(archived_summary, handle, separators=(",", ":"), sort_keys=True)
        handle.write("\n")

    final_quality_pass_assets = sum(
        final_by_asset.get(asset, {}).get("quality_pass") is True
        and status_by_asset.get(asset, {}).get("final_pair_quality_pass") is True
        for asset in assets
    )
    final_quality_rejections: dict[str, int] = {}
    for asset in assets:
        status = status_by_asset.get(asset, {})
        reasons = status.get("final_pair_quality_failures") or []
        for reason in reasons:
            key = str(reason)
            final_quality_rejections[key] = final_quality_rejections.get(key, 0) + 1
    final_quality_denominator = expected or len(assets)
    final_quality_rate = (
        final_quality_pass_assets / final_quality_denominator
        if final_quality_denominator
        else 0.0
    )

    manifest = {
        "schema_version": 2,
        "run_id": run_id,
        "source_sha": source_sha,
        "expected_symbols": expected,
        "rows_written": len(assets),
        "rows_with_final_acceptance_sample": len(final_by_asset),
        "rows_with_final_acceptance_quality_pass": final_quality_pass_assets,
        "final_sample_quality_pass_rate": round(final_quality_rate, 6),
        "final_sample_data_quality_pass": (
            final_quality_denominator > 0
            and final_quality_pass_assets == final_quality_denominator
            and len(final_by_asset) == final_quality_denominator
        ),
        "final_sample_quality_rejection_reasons": dict(sorted(final_quality_rejections.items())),
        "operational_pass_semantics": (
            "Capture coverage and operational gate only; it does not assert that "
            "the final per-symbol sample passed the paired-data quality gate."
        ),
        "rows_with_fallback_sample": sum(
            asset not in final_by_asset and asset in last_by_asset for asset in assets
        ),
        "rows_missing_sample": sum(
            asset not in final_by_asset and asset not in last_by_asset for asset in assets
        ),
        "operational_pass": bool(summary.get("operational_pass", False)),
        "artifact_policy": (
            "One final paired sample per common contract plus the complete run summary; "
            "intermediate journals and checkpoints are excluded from long-retention storage."
        ),
        "files": {
            csv_path.name: {"size_bytes": csv_path.stat().st_size, "sha256": _sha256(csv_path)},
            summary_gz.name: {
                "size_bytes": summary_gz.stat().st_size,
                "sha256": _sha256(summary_gz),
            },
        },
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(compact_capture_artifact(args.input_dir, args.output_dir), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
