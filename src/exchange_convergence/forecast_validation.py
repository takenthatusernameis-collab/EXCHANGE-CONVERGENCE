"""Chronological, non-overlapping convergence forecast validation.

A forecast is emitted only after a genuinely later holdout has matured and
beats a training-base-rate benchmark. Until then this module produces diagnostics
only; it never manufactures a probability from descriptive event frequencies.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOOKBACK = 30
ENTRY_Z = 1.5
DEFAULT_HORIZON_HOURS = 24
MIN_TRAIN_EVENTS = 100
MIN_HOLDOUT_EVENTS = 50
MAX_CALIBRATION_ERROR = 0.10
TARGET_NOTIONAL_USDT = 10.0


def _load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("quality_pass") is True:
                rows.append(row)
    return rows


def _bucket(z_score: float) -> str:
    if z_score < 2.0:
        return "1.5_to_2"
    if z_score < 3.0:
        return "2_to_3"
    return "3_plus"


def _event_samples(
    rows: list[dict[str, Any]], *, horizon_ms: int
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    grouped: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for row in rows:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["observed_at_ms"])
            spread = float(row["signed_spread_100_ln"])
            if asset and stamp > 0 and math.isfinite(spread):
                grouped[asset].append((stamp, spread))
        except (KeyError, TypeError, ValueError):
            continue

    samples: list[dict[str, Any]] = []
    latest_features: dict[str, dict[str, Any]] = {}
    max_delay_ms = max(5 * 60 * 1000, min(60 * 60 * 1000, int(horizon_ms * 0.05)))
    for asset, observations in grouped.items():
        observations = sorted(set(observations))
        timestamps = [item[0] for item in observations]
        next_eligible_ms = 0
        for index in range(LOOKBACK, len(observations)):
            stamp, spread = observations[index]
            history = [value for _, value in observations[index - LOOKBACK:index]]
            deviation = statistics.pstdev(history)
            if deviation <= 1e-12:
                continue
            z_score = (spread - statistics.mean(history)) / deviation
            if index == len(observations) - 1:
                latest_features[asset] = {
                    "latest_observed_at_ms": stamp,
                    "latest_signed_spread_100_ln": spread,
                    "absolute_z_score": abs(z_score),
                    "rich_venue": "bitget" if spread > 0 else "mexc" if spread < 0 else None,
                    "history_observations": len(history),
                }
            if abs(z_score) < ENTRY_Z or stamp < next_eligible_ms or abs(spread) < 0.01:
                continue
            target_time = stamp + horizon_ms
            future_index = bisect.bisect_left(timestamps, target_time)
            if future_index >= len(observations):
                continue
            future_stamp, future_spread = observations[future_index]
            if future_stamp > target_time + max_delay_ms:
                continue
            start_abs, end_abs = abs(spread), abs(future_spread)
            delta = start_abs - end_abs
            outcome = "converged" if end_abs <= start_abs * 0.5 else "adverse" if end_abs >= start_abs * 1.25 else "other"
            samples.append({
                "base_asset": asset,
                "origin_timestamp_ms": stamp,
                "outcome_timestamp_ms": future_stamp,
                "absolute_z_score": abs(z_score),
                "z_bucket": _bucket(abs(z_score)),
                "start_absolute_spread_pct_points": start_abs,
                "end_absolute_spread_pct_points": end_abs,
                "spread_contraction_pct_points": delta,
                "outcome": outcome,
            })
            # Prevent overlapping label windows for the same asset.
            next_eligible_ms = future_stamp
    samples.sort(key=lambda item: (item["origin_timestamp_ms"], item["base_asset"]))
    return samples, latest_features


def _wilson_lower(successes: int, total: int, z: float = 1.96) -> float:
    if total <= 0:
        return 0.0
    p = successes / total
    denom = 1 + z * z / total
    center = p + z * z / (2 * total)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * total)) / total)
    return max(0.0, (center - margin) / denom)


def build_report(
    source: Path,
    output: Path,
    *,
    now_ms: int | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
) -> dict[str, Any]:
    if horizon_hours <= 0:
        raise ValueError("horizon_hours must be positive")
    rows = _load_rows(source)
    horizon_ms = horizon_hours * 60 * 60 * 1000
    samples, latest_features = _event_samples(rows, horizon_ms=horizon_ms)
    cutoff = None
    train: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []
    if samples:
        origin_times = sorted({item["origin_timestamp_ms"] for item in samples})
        cutoff = origin_times[min(len(origin_times) - 1, int(len(origin_times) * 0.70))]
        train = [
            item for item in samples
            if item["origin_timestamp_ms"] < cutoff
            and item["outcome_timestamp_ms"] < cutoff
        ]
        holdout = [
            item for item in samples
            if item["origin_timestamp_ms"] >= cutoff
        ]

    train_wins = sum(item["outcome"] == "converged" for item in train)
    holdout_wins = sum(item["outcome"] == "converged" for item in holdout)
    train_probability = (train_wins + 1) / (len(train) + 2) if train else None
    holdout_rate = holdout_wins / len(holdout) if holdout else None
    brier = (
        sum((train_probability - (1.0 if item["outcome"] == "converged" else 0.0)) ** 2 for item in holdout) / len(holdout)
        if holdout and train_probability is not None else None
    )
    baseline_brier = (
        sum(((train_probability or 0.0) - (1.0 if item["outcome"] == "converged" else 0.0)) ** 2 for item in holdout) / len(holdout)
        if holdout and train_probability is not None else None
    )
    calibration_error = (
        abs(train_probability - holdout_rate)
        if train_probability is not None and holdout_rate is not None else None
    )
    train_buckets = {bucket: sum(item["z_bucket"] == bucket for item in train) for bucket in ("1.5_to_2", "2_to_3", "3_plus")}
    holdout_buckets = {bucket: sum(item["z_bucket"] == bucket for item in holdout) for bucket in ("1.5_to_2", "2_to_3", "3_plus")}
    bucket_coverage = all(train_buckets[b] >= 15 and holdout_buckets[b] >= 5 for b in train_buckets)
    # The single pooled probability is deliberately conservative; z-score buckets
    # are audited for coverage rather than fitted with underpowered per-bin rates.
    validated = bool(
        len(train) >= MIN_TRAIN_EVENTS
        and len(holdout) >= MIN_HOLDOUT_EVENTS
        and calibration_error is not None
        and calibration_error <= MAX_CALIBRATION_ERROR
        and brier is not None
        and baseline_brier is not None
        and brier < baseline_brier
        and bucket_coverage
    )
    mean_gain = (
        statistics.mean(item["spread_contraction_pct_points"] for item in train if item["outcome"] == "converged")
        if train_wins else None
    )
    adverse_rows = [item for item in train if item["spread_contraction_pct_points"] < 0]
    mean_loss = statistics.mean(item["spread_contraction_pct_points"] for item in adverse_rows) if adverse_rows else None
    probability = _wilson_lower(train_wins, len(train)) if validated else None
    candidate_forecasts: dict[str, Any] = {}
    if validated and probability is not None and mean_gain is not None and mean_loss is not None:
        p = probability
        for asset, feature in latest_features.items():
            z = float(feature["absolute_z_score"])
            if z < ENTRY_Z:
                continue
            gain_usdt = TARGET_NOTIONAL_USDT * mean_gain / 100.0
            loss_usdt = TARGET_NOTIONAL_USDT * mean_loss / 100.0
            candidate_forecasts[asset] = {
                **feature,
                "model_id": "basis-convergence-pooled-walk-forward-v1",
                "horizon_hours": horizon_hours,
                "holdout_validated": True,
                "holdout_probability_calibrated": train_probability,
                "conservative_convergence_probability": p,
                "convergence_scenario_gross_pnl_per_10_usdt_leg": gain_usdt,
                "adverse_scenario_gross_pnl_per_10_usdt_leg": loss_usdt,
                "expected_gross_pnl_per_10_usdt_leg": p * gain_usdt + (1 - p) * loss_usdt,
            }

    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    body: dict[str, Any] = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_file": source.name,
        "horizon_hours": horizon_hours,
        "raw_quality_observations": len(rows),
        "assets_with_latest_features": len(latest_features),
        "matured_non_overlapping_events": len(samples),
        "training_event_count": len(train),
        "holdout_event_count": len(holdout),
        "training_cutoff_ms": cutoff,
        "holdout_start_ms": min((item["origin_timestamp_ms"] for item in holdout), default=None),
        "holdout_end_ms": max((item["outcome_timestamp_ms"] for item in holdout), default=None),
        "training_convergence_rate": train_probability,
        "holdout_convergence_rate": holdout_rate,
        "holdout_brier_score": brier,
        "training_base_rate_brier_score": baseline_brier,
        "holdout_calibration_error": calibration_error,
        "training_z_bucket_counts": train_buckets,
        "holdout_z_bucket_counts": holdout_buckets,
        "holdout_validated": validated,
        "forecast_probabilities_emitted": bool(candidate_forecasts),
        "candidate_forecasts": candidate_forecasts,
        "validation_rules": {
            "lookback_observations": LOOKBACK,
            "entry_absolute_z_score": ENTRY_Z,
            "non_overlapping_per_asset": True,
            "training_fraction": 0.70,
            "minimum_training_events": MIN_TRAIN_EVENTS,
            "minimum_holdout_events": MIN_HOLDOUT_EVENTS,
            "minimum_training_events_per_z_bucket": 15,
            "minimum_holdout_events_per_z_bucket": 5,
            "maximum_calibration_error": MAX_CALIBRATION_ERROR,
            "requires_brier_improvement_over_training_base_rate": True,
            "probability_used_for_authorization": "95% Wilson lower bound of training convergence rate",
        },
        "status": "validated_walk_forward_forecast" if validated else "collecting_matured_independent_holdout_evidence",
        "blockers": [] if validated else [
            reason for condition, reason in (
                (len(train) >= MIN_TRAIN_EVENTS, "insufficient matured chronological training events"),
                (len(holdout) >= MIN_HOLDOUT_EVENTS, "insufficient matured independent holdout events"),
                (bucket_coverage, "insufficient event coverage across z-score strata"),
                (calibration_error is not None and calibration_error <= MAX_CALIBRATION_ERROR, "holdout calibration error exceeds limit or is unavailable"),
                (brier is not None and baseline_brier is not None and brier < baseline_brier, "holdout Brier score does not beat the training-base-rate benchmark"),
                (mean_loss is not None, "training sample does not contain a measurable adverse-loss scenario"),
            ) if not condition
        ],
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    body["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    body["validated_at_ms"] = now_ms
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(body, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--horizon-hours", type=int, default=DEFAULT_HORIZON_HOURS)
    args = parser.parse_args(argv)
    report = build_report(args.input, args.output, horizon_hours=args.horizon_hours)
    print(json.dumps({key: report[key] for key in (
        "horizon_hours", "matured_non_overlapping_events", "training_event_count",
        "holdout_event_count", "holdout_validated", "status", "blockers",
    )}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
