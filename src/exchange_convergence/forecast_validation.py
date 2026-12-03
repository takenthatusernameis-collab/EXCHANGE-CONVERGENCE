"""Chronological, non-overlapping convergence forecast validation.

Only a later, matured holdout that beats a simple training benchmark can
produce candidate probabilities. Descriptive event frequencies are never
promoted directly into a tradable forecast.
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

from .observation_quality import screen_research_observations

LOOKBACK = 30
DEFAULT_HORIZON_HOURS = 24
MIN_TRAIN_EVENTS = 100
MIN_HOLDOUT_EVENTS = 50
MIN_TRAIN_BLOCKS = 30
MIN_HOLDOUT_BLOCKS = 15
MIN_TRAIN_ASSETS = 20
MIN_HOLDOUT_ASSETS = 10
MIN_TRAIN_BUCKET_ASSETS = 10
MIN_HOLDOUT_BUCKET_ASSETS = 5
MAX_CALIBRATION_ERROR = 0.10
TARGET_NOTIONAL_USDT = 10.0
BUCKETS = ("below_1.5", "1.5_to_2", "2_to_3", "3_plus")


def _load_rows(path: Path) -> list[dict[str, Any]]:
    result = []
    if not path.exists():
        return result
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                result.append(row)
    return result


def _bucket(z_score: float) -> str:
    """Map absolute Z-score to a calibrated stratum, never an entry threshold."""
    if z_score < 1.5:
        return "below_1.5"
    return "1.5_to_2" if z_score < 2 else "2_to_3" if z_score < 3 else "3_plus"


def _event_samples(rows: list[dict[str, Any]], horizon_ms: int):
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

    samples = []
    latest_features = {}
    max_delay_ms = max(300_000, min(3_600_000, int(horizon_ms * 0.05)))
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
            z = (spread - statistics.mean(history)) / deviation
            if index == len(observations) - 1:
                latest_features[asset] = {
                    "latest_observed_at_ms": stamp,
                    "latest_signed_spread_100_ln": spread,
                    "absolute_z_score": abs(z),
                    "rich_venue": "bitget" if spread > 0 else "mexc" if spread < 0 else None,
                    "history_observations": len(history),
                }
            # No Z-score or minimum absolute-spread cutoff: retain all non-zero
            # matured observations in their own calibrated stratum. Final entry
            # authorization is decided later by candidate-specific profitability.
            if stamp < next_eligible_ms or spread == 0.0:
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
            outcome = (
                "converged" if end_abs <= start_abs * 0.5
                else "adverse" if end_abs >= start_abs * 1.25
                else "other"
            )
            samples.append({
                "base_asset": asset,
                "origin_timestamp_ms": stamp,
                "outcome_timestamp_ms": future_stamp,
                "absolute_z_score": abs(z),
                "z_bucket": _bucket(abs(z)),
                "spread_contraction_pct_points": delta,
                "outcome": outcome,
            })
            next_eligible_ms = future_stamp
    samples.sort(key=lambda item: (item["origin_timestamp_ms"], item["base_asset"]))
    return samples, latest_features


def _wilson_lower(successes: int, total: int) -> float:
    if total <= 0:
        return 0.0
    z = 1.96
    p = successes / total
    denom = 1 + z * z / total
    center = p + z * z / (2 * total)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * total)) / total)
    return max(0.0, (center - margin) / denom)


def _independent_block_id(stamp: int, horizon_ms: int, max_delay_ms: int) -> int | None:
    width = 2 * horizon_ms + max_delay_ms
    if stamp % width >= horizon_ms:
        return None
    return stamp // width


def _block_groups(samples: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sample in samples:
        grouped[int(sample["independent_block_id"])].append(sample)
    return grouped


def _block_rates(samples: list[dict[str, Any]], outcome: str) -> list[float]:
    return [
        sum(item["outcome"] == outcome for item in group) / len(group)
        for group in _block_groups(samples).values() if group
    ]


def _block_bound(rates: list[float], upper: bool = False) -> float:
    if len(rates) < 2:
        return 1.0 if upper else 0.0
    center = statistics.mean(rates)
    error = 1.96 * statistics.stdev(rates) / math.sqrt(len(rates))
    return max(0.0, min(1.0, center + error if upper else center - error))


def _block_delta(samples: list[dict[str, Any]], outcome: str) -> float | None:
    means = [
        statistics.mean(
            row["spread_contraction_pct_points"]
            for row in group if row["outcome"] == outcome
        )
        for group in _block_groups(samples).values()
        if any(row["outcome"] == outcome for row in group)
    ]
    return statistics.mean(means) if means else None


def _candidate_scenarios(
    *,
    conservative_convergence_probability: float,
    adverse_probability_conditional_on_failure: float,
    convergence_delta: float,
    adverse_delta: float,
    other_delta: float | None,
) -> list[dict[str, Any]] | None:
    """Build a complete probability partition without dropping unknown outcomes."""
    p_success = conservative_convergence_probability
    p_failure = 1.0 - p_success
    p_adverse = p_failure * adverse_probability_conditional_on_failure
    p_other = p_failure - p_adverse
    if p_other > 1e-12 and other_delta is None:
        return None
    scenarios = [
        {
            "name": "convergence",
            "probability": p_success,
            "gross_pnl_per_10_usdt_leg": TARGET_NOTIONAL_USDT * convergence_delta / 100,
        },
        {
            "name": "adverse_expansion",
            "probability": p_adverse,
            "gross_pnl_per_10_usdt_leg": TARGET_NOTIONAL_USDT * adverse_delta / 100,
        },
    ]
    if p_other > 1e-12:
        assert other_delta is not None
        scenarios.append({
            "name": "other",
            "probability": p_other,
            "gross_pnl_per_10_usdt_leg": TARGET_NOTIONAL_USDT * other_delta / 100,
        })
    probability_sum = sum(item["probability"] for item in scenarios)
    if abs(probability_sum - 1.0) > 1e-8:
        return None
    return scenarios


def _latest_features_from_live(
    live_rows: list[dict[str, Any]],
    historical_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    history_by_asset: dict[str, list[tuple[int, float]]] = defaultdict(list)
    live_by_asset: dict[str, dict[str, Any]] = {}
    for row in historical_rows:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["observed_at_ms"])
            spread = float(row["signed_spread_100_ln"])
            if asset and stamp > 0 and math.isfinite(spread):
                history_by_asset[asset].append((stamp, spread))
        except (KeyError, TypeError, ValueError):
            continue
    for row in live_rows:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["observed_at_ms"])
            spread = float(row["signed_spread_100_ln"])
            if asset and stamp > 0 and math.isfinite(spread):
                if asset not in live_by_asset or stamp > int(live_by_asset[asset]["observed_at_ms"]):
                    live_by_asset[asset] = row
        except (KeyError, TypeError, ValueError):
            continue

    features = {}
    for asset, live in live_by_asset.items():
        try:
            stamp = int(live["observed_at_ms"])
            spread = float(live["signed_spread_100_ln"])
        except (KeyError, TypeError, ValueError):
            continue
        history = sorted(
            (item for item in history_by_asset.get(asset, []) if item[0] < stamp),
            key=lambda item: item[0],
        )[-LOOKBACK:]
        if len(history) < LOOKBACK:
            continue
        values = [value for _, value in history]
        deviation = statistics.pstdev(values)
        if deviation <= 1e-12:
            continue
        z = (spread - statistics.mean(values)) / deviation
        features[asset] = {
            "latest_observed_at_ms": stamp,
            "latest_signed_spread_100_ln": spread,
            "absolute_z_score": abs(z),
            "rich_venue": "bitget" if spread > 0 else "mexc" if spread < 0 else None,
            "history_observations": len(values),
            "feature_source": "live_paired_market_observation_against_historical_daily_close_distribution",
        }
    return features




def _block_calibration_error(
    holdout: list[dict[str, Any]],
    probabilities: dict[str, float | None],
) -> tuple[float | None, dict[str, dict[str, float | int]]]:
    """Compare predictions with equal-weight means of independent holdout block rates."""
    block_groups = _block_groups(holdout)
    details: dict[str, dict[str, float | int]] = {}
    weighted_error = 0.0
    total_weight = 0
    for bucket in BUCKETS:
        predicted = probabilities.get(bucket)
        if predicted is None:
            continue
        block_rates = []
        for group in block_groups.values():
            subset = [row for row in group if row["z_bucket"] == bucket]
            if subset:
                block_rates.append(
                    sum(row["outcome"] == "converged" for row in subset) / len(subset)
                )
        if not block_rates:
            continue
        observed = statistics.mean(block_rates)
        error = abs(float(predicted) - observed)
        weight = len(block_rates)
        details[bucket] = {
            "predicted_probability": float(predicted),
            "observed_block_mean_probability": observed,
            "holdout_block_count": weight,
            "absolute_error": error,
        }
        weighted_error += error * weight
        total_weight += weight
    return (weighted_error / total_weight if total_weight else None), details


def build_report(
    source: Path,
    output: Path,
    *,
    now_ms: int | None = None,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    historical_source: Path | None = None,
) -> dict[str, Any]:
    if horizon_hours <= 0:
        raise ValueError("horizon_hours must be positive")
    raw_rows = _load_rows(source)
    rows, quality_rejections = screen_research_observations(raw_rows)
    if historical_source is not None:
        historical_raw_rows = _load_rows(historical_source)
        historical_rows = [
            row for row in historical_raw_rows
            if row.get("source_type") == "historical_daily_candle_close"
            and row.get("quality_pass") is True
        ]
        samples, _ = _event_samples(historical_rows, horizon_hours * 3_600_000)
        latest_features = _latest_features_from_live(rows, historical_rows)
    else:
        historical_raw_rows = raw_rows
        historical_rows = rows
        samples, latest_features = _event_samples(rows, horizon_hours * 3_600_000)
    horizon_ms = horizon_hours * 3_600_000
    max_delay_ms = max(300_000, min(3_600_000, int(horizon_ms * 0.05)))
    independent_samples = []
    for sample in samples:
        block_id = _independent_block_id(
            int(sample["origin_timestamp_ms"]), horizon_ms, max_delay_ms
        )
        if block_id is not None:
            independent_samples.append({**sample, "independent_block_id": block_id})
    block_ids = sorted({int(x["independent_block_id"]) for x in independent_samples})
    split_index = int(len(block_ids) * 0.70)
    training_blocks, holdout_blocks = block_ids[:split_index], block_ids[split_index:]
    train_set, holdout_set = set(training_blocks), set(holdout_blocks)
    train = [x for x in independent_samples if x["independent_block_id"] in train_set]
    holdout = [x for x in independent_samples if x["independent_block_id"] in holdout_set]
    cutoff = min((x["origin_timestamp_ms"] for x in holdout), default=None)

    train_by = {bucket: [x for x in train if x["z_bucket"] == bucket] for bucket in BUCKETS}
    holdout_by = {bucket: [x for x in holdout if x["z_bucket"] == bucket] for bucket in BUCKETS}
    train_counts = {bucket: len(train_by[bucket]) for bucket in BUCKETS}
    holdout_counts = {bucket: len(holdout_by[bucket]) for bucket in BUCKETS}
    train_block_counts = {b: len({x["independent_block_id"] for x in train_by[b]}) for b in BUCKETS}
    holdout_block_counts = {b: len({x["independent_block_id"] for x in holdout_by[b]}) for b in BUCKETS}
    train_bucket_asset_counts = {
        b: len({x["base_asset"] for x in train_by[b]}) for b in BUCKETS
    }
    holdout_bucket_asset_counts = {
        b: len({x["base_asset"] for x in holdout_by[b]}) for b in BUCKETS
    }
    training_asset_count = len({x["base_asset"] for x in train})
    holdout_asset_count = len({x["base_asset"] for x in holdout})
    bucket_coverage = all(
        train_counts[b] >= 15 and holdout_counts[b] >= 5
        and train_block_counts[b] >= 10 and holdout_block_counts[b] >= 5
        and train_bucket_asset_counts[b] >= MIN_TRAIN_BUCKET_ASSETS
        and holdout_bucket_asset_counts[b] >= MIN_HOLDOUT_BUCKET_ASSETS
        for b in BUCKETS
    )
    cross_sectional_coverage = (
        training_asset_count >= MIN_TRAIN_ASSETS
        and holdout_asset_count >= MIN_HOLDOUT_ASSETS
    )

    global_rates = _block_rates(train, "converged")
    global_rate = (sum(global_rates) + 1) / (len(global_rates) + 2) if global_rates else None
    p_by_bucket = {}
    for bucket in BUCKETS:
        rates = _block_rates(train_by[bucket], "converged")
        p_by_bucket[bucket] = (sum(rates) + 1) / (len(rates) + 2) if rates else None

    brier = baseline_brier = ece = None
    calibration_by_bucket: dict[str, dict[str, float | int]] = {}
    if holdout and global_rate is not None and bucket_coverage:
        brier_blocks, baseline_blocks = [], []
        for group in _block_groups(holdout).values():
            brier_blocks.append(statistics.mean(
                (p_by_bucket[x["z_bucket"]] - (x["outcome"] == "converged")) ** 2 for x in group
            ))
            baseline_blocks.append(statistics.mean(
                (global_rate - (x["outcome"] == "converged")) ** 2 for x in group
            ))
        brier = statistics.mean(brier_blocks) if brier_blocks else None
        baseline_brier = statistics.mean(baseline_blocks) if baseline_blocks else None
        ece, calibration_by_bucket = _block_calibration_error(holdout, p_by_bucket)

    scenario_stats = {}
    for bucket in BUCKETS:
        group = train_by[bucket]
        adverse_conditional_rates = []
        for block_rows in _block_groups(group).values():
            failures = [x for x in block_rows if x["outcome"] != "converged"]
            if failures:
                adverse_conditional_rates.append(
                    sum(x["outcome"] == "adverse" for x in failures) / len(failures)
                )
        scenario_stats[bucket] = {
            "convergence_probability": p_by_bucket[bucket],
            "conservative_convergence_probability": _block_bound(
                _block_rates(group, "converged")
            ) if group else None,
            "adverse_probability_conditional_on_failure": _block_bound(
                adverse_conditional_rates, upper=True
            ) if adverse_conditional_rates else 1.0,
            "mean_convergence_delta": _block_delta(group, "converged"),
            "mean_adverse_delta": _block_delta(group, "adverse"),
            "mean_other_delta": _block_delta(group, "other"),
            "training_count": len(group),
            "holdout_count": len(holdout_by[bucket]),
            "training_block_count": train_block_counts[bucket],
            "holdout_block_count": holdout_block_counts[bucket],
        }
    validated = bool(
        len(train) >= MIN_TRAIN_EVENTS and len(holdout) >= MIN_HOLDOUT_EVENTS
        and len(training_blocks) >= MIN_TRAIN_BLOCKS
        and len(holdout_blocks) >= MIN_HOLDOUT_BLOCKS
        and cross_sectional_coverage
        and bucket_coverage
        and ece is not None and ece <= MAX_CALIBRATION_ERROR
        and brier is not None and baseline_brier is not None and brier < baseline_brier
    )

    candidate_forecasts = {}
    if validated:
        for asset, feature in latest_features.items():
            z = float(feature["absolute_z_score"])
            stats = scenario_stats[_bucket(z)]
            p_success = stats["conservative_convergence_probability"]
            gain, adverse_delta = stats["mean_convergence_delta"], stats["mean_adverse_delta"]
            if p_success is None or gain is None or adverse_delta is None:
                continue
            scenarios = _candidate_scenarios(
                conservative_convergence_probability=float(p_success),
                adverse_probability_conditional_on_failure=float(
                    stats["adverse_probability_conditional_on_failure"]
                ),
                convergence_delta=float(gain),
                adverse_delta=float(adverse_delta),
                other_delta=(
                    float(stats["mean_other_delta"])
                    if stats["mean_other_delta"] is not None else None
                ),
            )
            if scenarios is None:
                continue
            candidate_forecasts[asset] = {
                **feature,
                "z_bucket": _bucket(z),
                "model_id": "basis-convergence-pooled-walk-forward-v3-profitability-only-entry",
                "horizon_hours": horizon_hours,
                "holdout_validated": True,
                "holdout_probability_calibrated": stats["convergence_probability"],
                "conservative_convergence_probability": p_success,
                "scenarios": scenarios,
                "expected_gross_pnl_per_10_usdt_leg": sum(
                    x["probability"] * x["gross_pnl_per_10_usdt_leg"] for x in scenarios
                ),
            }

    blockers = []
    if len(train) < MIN_TRAIN_EVENTS:
        blockers.append("insufficient matured chronological training events")
    if len(holdout) < MIN_HOLDOUT_EVENTS:
        blockers.append("insufficient matured independent holdout events")
    if len(training_blocks) < MIN_TRAIN_BLOCKS:
        blockers.append("insufficient non-overlapping training time blocks")
    if len(holdout_blocks) < MIN_HOLDOUT_BLOCKS:
        blockers.append("insufficient non-overlapping independent holdout time blocks")
    if not cross_sectional_coverage:
        blockers.append("insufficient distinct-asset coverage across training and holdout")
    if not bucket_coverage:
        blockers.append("insufficient event, block or distinct-asset coverage across predeclared z-score strata, including below_1.5")
    if ece is None or ece > MAX_CALIBRATION_ERROR:
        blockers.append("holdout calibration error exceeds limit or is unavailable")
    if brier is None or baseline_brier is None or brier >= baseline_brier:
        blockers.append("holdout Brier score does not beat the training-base-rate benchmark")
    if validated and not candidate_forecasts:
        blockers.append("validated model has no current candidate with complete positive and adverse scenarios")

    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    body = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_file": source.name,
        "historical_source_file": historical_source.name if historical_source else source.name,
        "horizon_hours": horizon_hours,
        "raw_observation_rows": len(raw_rows),
        "raw_quality_observations": len(rows),
        "historical_observation_rows": len(historical_raw_rows),
        "historical_assets": len({str(row.get("base_asset", "")).upper() for row in historical_rows}),
        "quality_rejected_observations": sum(quality_rejections.values()),
        "quality_rejection_reasons": quality_rejections,
        "quality_screen_version": 1,
        "assets_with_latest_features": len(latest_features),
        "matured_non_overlapping_events": len(samples),
        "matured_independent_events": len(independent_samples),
        "training_event_count": len(train),
        "holdout_event_count": len(holdout),
        "training_independent_block_count": len(training_blocks),
        "holdout_independent_block_count": len(holdout_blocks),
        "training_asset_count": training_asset_count,
        "holdout_asset_count": holdout_asset_count,
        "minimum_training_asset_count": MIN_TRAIN_ASSETS,
        "minimum_holdout_asset_count": MIN_HOLDOUT_ASSETS,
        "training_asset_count_by_bucket": train_bucket_asset_counts,
        "holdout_asset_count_by_bucket": holdout_bucket_asset_counts,
        "independent_block_width_ms": 2 * horizon_ms + max_delay_ms,
        "training_cutoff_ms": cutoff,
        "holdout_start_ms": min((x["origin_timestamp_ms"] for x in holdout), default=None),
        "holdout_end_ms": max((x["outcome_timestamp_ms"] for x in holdout), default=None),
        "training_convergence_rate": global_rate,
        "holdout_convergence_rate": (
            statistics.mean(_block_rates(holdout, "converged")) if holdout else None
        ),
        "holdout_brier_score": brier,
        "training_base_rate_brier_score": baseline_brier,
        "holdout_calibration_error": ece,
        "holdout_calibration_error_method": "weighted absolute gap between training bucket probabilities and equal-weight independent holdout block means",
        "holdout_calibration_by_z_bucket": calibration_by_bucket,
        "training_z_bucket_counts": train_counts,
        "holdout_z_bucket_counts": holdout_counts,
        "training_z_bucket_block_counts": train_block_counts,
        "holdout_z_bucket_block_counts": holdout_block_counts,
        "training_probability_by_z_bucket": p_by_bucket,
        "training_scenario_stats_by_z_bucket": scenario_stats,
        "holdout_validated": validated,
        "forecast_probabilities_emitted": bool(candidate_forecasts),
        "candidate_forecasts": candidate_forecasts,
        "validation_rules": {
            "lookback_observations": LOOKBACK,
                        "candidate_entry_filter": "no_z_score_or_absolute_spread_cutoff_profitability_only",
            "z_score_role": "forecast_stratification_only_not_an_entry_threshold",
            "z_score_strata": list(BUCKETS),
            "non_overlapping_per_asset": True,
            "training_fraction": 0.70,
            "minimum_training_events": MIN_TRAIN_EVENTS,
            "minimum_holdout_events": MIN_HOLDOUT_EVENTS,
            "minimum_training_independent_blocks": MIN_TRAIN_BLOCKS,
            "minimum_holdout_independent_blocks": MIN_HOLDOUT_BLOCKS,
            "independent_block_policy": "first horizon of each (2*horizon + max_delay) UTC epoch block; remaining block is an outcome embargo",
            "minimum_training_events_per_z_bucket": 15,
            "minimum_holdout_events_per_z_bucket": 5,
            "maximum_calibration_error": MAX_CALIBRATION_ERROR,
            "brier_must_beat_training_base_rate": True,
            "authorization_probability": "one-sided 95% independent-block normal lower bound",
        },
        "status": "validated_walk_forward_forecast" if validated else "collecting_matured_independent_holdout_evidence",
        "blockers": blockers,
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    body["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    body["validated_at_ms"] = now_ms
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(body, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return body


def refresh_current_candidate_features(
    *,
    forecast_report: Path,
    live_source: Path,
    historical_source: Path,
    candidate_refresh_summary: Path,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Refresh shortlisted live features without retraining the validated holdout."""
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    report = json.loads(forecast_report.read_text(encoding="utf-8"))
    if report.get("status") != "validated_walk_forward_forecast" or report.get("holdout_validated") is not True:
        raise ValueError("candidate feature refresh requires a validated walk-forward report")
    report_hash = str(report.get("report_sha256", ""))
    hash_body = {
        key: value for key, value in report.items()
        if key not in {"report_sha256", "validated_at_ms"}
    }
    canonical = json.dumps(
        hash_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(report_hash) != 64 or hashlib.sha256(canonical).hexdigest() != report_hash:
        raise ValueError("validated forecast integrity hash mismatch before live-feature refresh")
    validated_at = int(report.get("validated_at_ms", 0) or 0)
    holdout_end = int(report.get("holdout_end_ms", 0) or 0)
    if validated_at < holdout_end or validated_at > now_ms + 1_000:
        raise ValueError("validated forecast timestamp is inconsistent with its holdout")
    if now_ms - validated_at > 60 * 60 * 1000:
        raise ValueError("validated forecast is older than the one-hour refresh limit")

    refresh = json.loads(candidate_refresh_summary.read_text(encoding="utf-8"))
    selected = {
        str(asset).upper()
        for asset in refresh.get("selected_candidate_assets", [])
        if str(asset).strip()
    }
    diagnostics = refresh.get("diagnostics")
    refreshed = {
        str(row.get("base_asset", "")).upper()
        for row in diagnostics
        if isinstance(row, dict)
        and row.get("status") == "refreshed"
        and row.get("quality_pass") is True
        and row.get("funding_refresh_status") == "complete"
    } if isinstance(diagnostics, list) else set()
    eligible_refreshes = selected & refreshed

    live_rows, live_rejections = screen_research_observations(_load_rows(live_source))
    historical_raw = _load_rows(historical_source)
    historical_rows = [
        row for row in historical_raw
        if row.get("source_type") == "historical_daily_candle_close"
        and row.get("quality_pass") is True
    ]
    latest_features = _latest_features_from_live(live_rows, historical_rows)
    scenario_stats = report.get("training_scenario_stats_by_z_bucket")
    if not isinstance(scenario_stats, dict):
        raise ValueError("validated forecast is missing training scenario statistics")
    forecasts = report.get("candidate_forecasts")
    if not isinstance(forecasts, dict):
        raise ValueError("validated forecast candidate map is malformed")

    updated: list[str] = []
    blockers: dict[str, str] = {}
    for asset in sorted(eligible_refreshes):
        previous = forecasts.get(asset)
        feature = latest_features.get(asset)
        if not isinstance(previous, dict):
            blockers[asset] = "candidate_forecast_missing_from_validated_report"
            continue
        if feature is None:
            blockers[asset] = "fresh_candidate_feature_missing_or_failed_research_screen"
            continue
        stamp = int(feature.get("latest_observed_at_ms", 0) or 0)
        if stamp <= 0 or stamp > now_ms + 1_000 or now_ms - stamp > 120_000:
            blockers[asset] = "fresh_candidate_feature_timestamp_outside_120s_tolerance"
            continue
        z = float(feature["absolute_z_score"])
        bucket = _bucket(z)
        stats = scenario_stats.get(bucket)
        if not isinstance(stats, dict):
            blockers[asset] = f"training_scenario_statistics_missing_for_{bucket}"
            continue
        p_success = stats.get("conservative_convergence_probability")
        gain = stats.get("mean_convergence_delta")
        adverse_delta = stats.get("mean_adverse_delta")
        adverse_conditional = stats.get("adverse_probability_conditional_on_failure")
        if None in (p_success, gain, adverse_delta, adverse_conditional):
            blockers[asset] = f"incomplete_training_scenario_statistics_for_{bucket}"
            continue
        scenarios = _candidate_scenarios(
            conservative_convergence_probability=float(p_success),
            adverse_probability_conditional_on_failure=float(adverse_conditional),
            convergence_delta=float(gain),
            adverse_delta=float(adverse_delta),
            other_delta=(
                float(stats["mean_other_delta"])
                if stats.get("mean_other_delta") is not None else None
            ),
        )
        if scenarios is None:
            blockers[asset] = f"incomplete_probability_partition_for_{bucket}"
            continue
        forecasts[asset] = {
            **previous,
            **feature,
            "z_bucket": bucket,
            "holdout_validated": True,
            "holdout_probability_calibrated": stats.get("convergence_probability"),
            "conservative_convergence_probability": float(p_success),
            "scenarios": scenarios,
            "expected_gross_pnl_per_10_usdt_leg": sum(
                float(item["probability"]) * float(item["gross_pnl_per_10_usdt_leg"])
                for item in scenarios
            ),
        }
        updated.append(asset)

    report["candidate_feature_refresh"] = {
        "refreshed_at_ms": now_ms,
        "selected_candidate_assets": sorted(selected),
        "fresh_paired_book_and_funding_assets": sorted(eligible_refreshes),
        "updated_candidate_assets": updated,
        "blocked_candidates": blockers,
        "live_quality_rejections": live_rejections,
        "holdout_retrained": False,
        "holdout_validation_preserved": True,
        "validated_at_ms_preserved": validated_at,
    }
    hash_body = {
        key: value for key, value in report.items()
        if key not in {"report_sha256", "validated_at_ms"}
    }
    canonical = json.dumps(
        hash_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    report["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    report["validated_at_ms"] = validated_at
    forecast_report.write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return report["candidate_feature_refresh"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--historical-input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--horizon-hours", type=int, default=DEFAULT_HORIZON_HOURS)
    parser.add_argument("--refresh-current-features", action="store_true")
    parser.add_argument("--candidate-refresh-summary", type=Path)
    args = parser.parse_args(argv)
    if args.refresh_current_features:
        if args.historical_input is None or args.candidate_refresh_summary is None:
            parser.error("--refresh-current-features requires --historical-input and --candidate-refresh-summary")
        result = refresh_current_candidate_features(
            forecast_report=args.output,
            live_source=args.input,
            historical_source=args.historical_input,
            candidate_refresh_summary=args.candidate_refresh_summary,
        )
        print(json.dumps(result, indent=2))
        return 0
    report = build_report(
        args.input, args.output, horizon_hours=args.horizon_hours,
        historical_source=args.historical_input,
    )
    print(json.dumps({key: report[key] for key in (
        "horizon_hours", "matured_non_overlapping_events", "training_event_count",
        "holdout_event_count", "holdout_validated", "status", "blockers",
    )}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
