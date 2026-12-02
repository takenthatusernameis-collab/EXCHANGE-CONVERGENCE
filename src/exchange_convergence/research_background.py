"""Background convergence event-study worker.

This worker builds descriptive, explicitly exploratory forward outcomes from
persisted one-minute paired spreads. It does not emit calibrated probabilities,
authorize trades, or modify the live paper portfolio.
"""
from __future__ import annotations

import argparse
import bisect
import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .observation_quality import screen_research_observations

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
LIVE_OBSERVATION_RETENTION_DAYS = 16
EXECUTION_RISK_RETENTION_HOURS = 48


HORIZONS_MS = {
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "12h": 12 * 60 * 60 * 1000,
    "24h": 24 * 60 * 60 * 1000,
    "3d": 3 * 24 * 60 * 60 * 1000,
    "7d": 7 * 24 * 60 * 60 * 1000,
}


def _rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    result = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                result.append(row)
    return result


def merge_execution_risk_observations(
    source: Path,
    state_dir: Path,
    *,
    now_ms: int | None = None,
    retention_hours: int = EXECUTION_RISK_RETENTION_HOURS,
) -> dict[str, int]:
    """Merge a risk-only observation stream without polluting forecast features."""
    if retention_hours <= 0:
        raise ValueError("execution-risk retention must be positive")
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    cutoff_ms = now_ms - retention_hours * HOUR_MS
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "recent_execution_risk_observations.jsonl"

    existing_raw = _rows(target)
    incoming_raw = _rows(source)
    existing, _ = screen_research_observations(existing_raw)
    combined, rejected = screen_research_observations([*existing_raw, *incoming_raw])
    retained = [
        row for row in combined
        if cutoff_ms <= int(row["observed_at_ms"]) <= now_ms
    ]
    retained.sort(
        key=lambda row: (int(row["observed_at_ms"]), str(row["base_asset"]).upper())
    )
    existing_keys = {
        (str(row["base_asset"]).upper(), int(row["observed_at_ms"]))
        for row in existing
        if cutoff_ms <= int(row["observed_at_ms"]) <= now_ms
    }
    retained_keys = {
        (str(row["base_asset"]).upper(), int(row["observed_at_ms"]))
        for row in retained
    }
    temporary = target.with_suffix(".jsonl.tmp")
    temporary.write_text(
        "".join(
            json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
            for row in retained
        ),
        encoding="utf-8",
    )
    temporary.replace(target)
    return {
        "added": len(retained_keys - existing_keys),
        "retained": len(retained),
        "expired_or_rejected": max(0, len(existing_raw) + len(incoming_raw) - len(retained)),
        "quality_rejections": sum(rejected.values()),
    }


def append_observations(
    source: Path,
    state_dir: Path,
    *,
    now_ms: int | None = None,
    retention_days: int = LIVE_OBSERVATION_RETENTION_DAYS,
) -> int:
    """Keep the latest quality-passed sample per asset/hour for recent diagnostics.

    Full per-run captures remain archived separately. The long 24-hour forecast
    history is stored in the compact daily-basis ledger, so this live feature
    cache can be bounded without shortening the independent forecast holdout.
    """
    if retention_days < 8:
        raise ValueError("retention_days must be at least 8 for the 7-day event study")
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    cutoff_ms = now_ms - retention_days * DAY_MS
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "research_observations.jsonl"

    existing = screen_research_observations(_rows(target))[0]
    incoming = screen_research_observations(_rows(source))[0]

    # Keep a separate short high-frequency tape for one-minute legging-risk
    # calibration. This helper re-screens the combined source once, so both
    # capture streams use identical quality and duplicate/conflict rules.
    merge_execution_risk_observations(source, state_dir, now_ms=now_ms)
    selected: dict[tuple[str, int], dict[str, Any]] = {}
    for row in existing:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["observed_at_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if not asset or stamp < cutoff_ms or stamp > now_ms:
            continue
        key = (asset, stamp // HOUR_MS)
        if key not in selected or stamp > int(selected[key]["observed_at_ms"]):
            selected[key] = row

    new_buckets: set[tuple[str, int]] = set()
    for row in incoming:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["observed_at_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if not asset or stamp < cutoff_ms or stamp > now_ms:
            continue
        key = (asset, stamp // HOUR_MS)
        previous = selected.get(key)
        if previous is None:
            selected[key] = row
            new_buckets.add(key)
        elif stamp > int(previous["observed_at_ms"]):
            selected[key] = row

    ordered = sorted(
        selected.values(),
        key=lambda row: (int(row["observed_at_ms"]), str(row["base_asset"]).upper()),
    )
    temporary = target.with_suffix(".jsonl.tmp")
    temporary.write_text(
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in ordered),
        encoding="utf-8",
    )
    temporary.replace(target)
    return len(new_buckets)


def build_report(source: Path, output: Path, *, now_ms: int | None = None) -> dict[str, Any]:
    raw_rows = _rows(source)
    rows, quality_rejections = screen_research_observations(raw_rows)
    by_asset: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        try:
            asset = str(row["base_asset"])
            stamp = int(row["observed_at_ms"])
            spread = float(row["signed_spread_100_ln"])
            if not asset or stamp <= 0:
                continue
            by_asset[asset].append({"timestamp_ms": stamp, "spread": spread})
        except (KeyError, TypeError, ValueError):
            continue

    horizons: dict[str, Any] = {}
    for label, horizon in HORIZONS_MS.items():
        changes: list[float] = []
        convergence: list[bool] = []
        adverse: list[bool] = []
        for observations in by_asset.values():
            observations.sort(key=lambda item: item["timestamp_ms"])
            timestamps = [item["timestamp_ms"] for item in observations]
            # Binary search avoids quadratic scans as the persistent ledger grows.
            for origin in observations:
                target_time = origin["timestamp_ms"] + horizon
                future_index = bisect.bisect_left(timestamps, target_time)
                if future_index >= len(observations):
                    continue
                future = observations[future_index]
                max_delay = max(5 * 60 * 1000, min(60 * 60 * 1000, int(horizon * 0.05)))
                if future["timestamp_ms"] > target_time + max_delay:
                    continue
                start_abs = abs(origin["spread"])
                end_abs = abs(future["spread"])
                if start_abs <= 0.01:
                    continue
                change = (end_abs - start_abs) / start_abs
                changes.append(change)
                convergence.append(end_abs < start_abs)
                adverse.append(end_abs > start_abs * 1.25)
        matured = len(changes)
        horizons[label] = {
            "matured_observations": matured,
            "convergence_fraction_descriptive": (
                sum(convergence) / matured if matured else None
            ),
            "adverse_expansion_over_25pct_fraction_descriptive": (
                sum(adverse) / matured if matured else None
            ),
            "median_relative_absolute_spread_change": (
                statistics.median(changes) if matured else None
            ),
            "status": "exploratory_only_not_forecast_validation",
        }

    report = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_file": source.name,
        "raw_observation_rows": len(raw_rows),
        "quality_accepted_observations": len(rows),
        "quality_rejected_observations": sum(quality_rejections.values()),
        "quality_rejection_reasons": quality_rejections,
        "assets_with_observations": len(by_asset),
        "horizons": horizons,
        "research_status": "background_event_study_exploratory",
        "forecast_probabilities_emitted": False,
        "holdout_validated": False,
        "paper_entry_authorized": False,
        "limitations": [
            "Observational outcomes are not causal or calibrated forecasts.",
            "Overlapping origin observations are dependent and are not independent samples.",
            "All persisted rows are re-screened for freshness, source-time alignment, price-scale consistency and robust cross-sectional spread outliers.",
            "Only strictly matured forward observations are included at each horizon.",
            "The untouched chronological holdout and probability calibration gates remain separate.",
        ],
        "observation_storage_policy": {
            "frequency": "latest quality-passed observation per asset per UTC hour",
            "retention_days": LIVE_OBSERVATION_RETENTION_DAYS,
            "full_capture_archives": "per-run GitHub Actions artifacts and daily release bundles",
            "long_horizon_forecast_history": "separate 120-day matched daily-basis ledger",
            "execution_risk_tape": f"synchronized one-minute execution-risk observations retained for {EXECUTION_RISK_RETENTION_HOURS} hours",
        },
        "next_background_tasks": [
            "accumulate enough matured non-overlapping 24h events for the predefined training and holdout minimums",
            "test forecast calibration and adverse-expansion stability across independent time periods",
            "verify multi-day capture coverage, state-branch persistence and rerun idempotency",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--append-file", type=Path)
    parser.add_argument("--merge-risk-file", type=Path)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--evaluate", action="store_true")
    args = parser.parse_args(argv)
    if args.append_file:
        added = append_observations(args.append_file, args.state_dir)
        print(json.dumps({"observations_added": added}))
    if args.merge_risk_file:
        merged = merge_execution_risk_observations(args.merge_risk_file, args.state_dir)
        print(json.dumps({"execution_risk_merge": merged}, sort_keys=True))
    if args.evaluate:
        report = build_report(
            args.state_dir / "research_observations.jsonl",
            args.state_dir / "background_event_study.json",
        )
        print(json.dumps({
            "raw_observation_rows": report["raw_observation_rows"],
            "assets_with_observations": report["assets_with_observations"],
            "horizons": report["horizons"],
            "paper_entry_authorized": False,
        }, indent=2))
    if not args.append_file and not args.merge_risk_file and not args.evaluate:
        parser.error("at least one of --append-file, --merge-risk-file or --evaluate is required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
