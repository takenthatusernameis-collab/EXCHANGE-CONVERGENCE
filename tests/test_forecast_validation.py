import json
import math

from exchange_convergence.forecast_validation import _bucket, _event_samples, build_report


def _row(asset, stamp, spread):
    return {
        "base_asset": asset,
        "observed_at_ms": stamp,
        "signed_spread_100_ln": str(spread),
        "bitget_mid": str(math.exp(float(spread) / 100)),
        "mexc_mid": "1",
        "bitget_book_age_ms": 1000,
        "mexc_book_age_ms": 1200,
        "source_timestamp_skew_ms": 500,
        "quality_pass": True,
    }


def test_event_samples_use_future_observation_after_full_horizon():
    minute = 60_000
    rows = []
    for index in range(91):
        if index < 30:
            spread = 0.001 if index % 2 else -0.001
        elif index == 30:
            spread = 0.10
        elif index == 90:
            spread = 0.01
        else:
            spread = 0.001 if index % 2 else -0.001
        rows.append(_row("BTC", 1_700_000_000_000 + index * minute, spread))

    samples, _ = _event_samples(rows, horizon_ms=60 * minute)

    assert samples
    first = samples[0]
    assert first["origin_timestamp_ms"] == 1_700_000_000_000 + 30 * minute
    assert first["outcome_timestamp_ms"] >= first["origin_timestamp_ms"] + 60 * minute
    assert first["outcome"] == "converged"


def test_low_z_score_and_small_nonzero_spread_are_not_entry_cutoffs():
    minute = 60_000
    start = 1_700_000_000_000
    rows = [
        _row("LOWZ", start + index * minute, 0.00090 if index % 2 else 0.00091)
        for index in range(30)
    ]
    rows.append(_row("LOWZ", start + 30 * minute, 0.000905))
    rows.extend(
        _row("LOWZ", start + index * minute, 0.000905)
        for index in range(31, 90)
    )
    rows.append(_row("LOWZ", start + 90 * minute, 0.00045))

    samples, _ = _event_samples(rows, horizon_ms=60 * minute)

    assert len(samples) == 1
    assert samples[0]["absolute_z_score"] < 1.5
    assert samples[0]["z_bucket"] == "below_1.5"
    assert samples[0]["outcome"] == "converged"
    assert _bucket(0.0) == "below_1.5"
    assert _bucket(1.4999) == "below_1.5"
    assert _bucket(1.5) == "1.5_to_2"


def test_forecast_report_fails_closed_without_matured_holdout(tmp_path):
    source = tmp_path / "observations.jsonl"
    output = tmp_path / "forecast.json"
    rows = [
        _row("BTC", 1_700_000_000_000 + index * 60_000, 0.001 * (index % 2 or 1))
        for index in range(60)
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    report = build_report(source, output, now_ms=1_700_000_000_000 + 60 * 60_000)

    assert report["holdout_validated"] is False
    assert report["forecast_probabilities_emitted"] is False
    assert report["candidate_forecasts"] == {}
    assert "insufficient matured independent holdout events" in report["blockers"]
    assert json.loads(output.read_text())["report_sha256"] == report["report_sha256"]



def test_independent_time_blocks_include_embargo_after_each_outcome_window():
    from exchange_convergence.forecast_validation import _independent_block_id

    horizon = 24 * 60 * 60 * 1000
    delay = 60 * 60 * 1000
    width = 2 * horizon + delay
    start = 1_700_000_000_000
    assert _independent_block_id(start, horizon, delay) == start // width
    assert _independent_block_id(start + horizon, horizon, delay) is None
    assert _independent_block_id(start + width, horizon, delay) == (start + width) // width



def test_candidate_scenarios_never_renormalize_away_an_unobserved_outcome():
    from exchange_convergence.forecast_validation import _candidate_scenarios

    blocked = _candidate_scenarios(
        conservative_convergence_probability=0.60,
        adverse_probability_conditional_on_failure=0.50,
        convergence_delta=0.5,
        adverse_delta=-0.3,
        other_delta=None,
    )
    assert blocked is None

    scenarios = _candidate_scenarios(
        conservative_convergence_probability=0.60,
        adverse_probability_conditional_on_failure=0.50,
        convergence_delta=0.5,
        adverse_delta=-0.3,
        other_delta=0.05,
    )
    assert scenarios is not None
    assert {item["name"] for item in scenarios} == {
        "convergence", "adverse_expansion", "other",
    }
    assert abs(sum(item["probability"] for item in scenarios) - 1.0) < 1e-10
    assert [item["probability"] for item in scenarios] == [0.6, 0.2, 0.2]



def test_live_candidate_features_use_only_prior_historical_daily_closes():
    from exchange_convergence.forecast_validation import _latest_features_from_live

    day = 86_400_000
    history = [
        {
            "base_asset": "BTC",
            "observed_at_ms": 1_700_000_000_000 + index * day,
            "signed_spread_100_ln": str((index % 2) * 0.02 - 0.01),
        }
        for index in range(35)
    ]
    live_stamp = 1_700_000_000_000 + 35 * day
    live = [{
        "base_asset": "BTC",
        "observed_at_ms": live_stamp,
        "signed_spread_100_ln": "0.10",
    }]

    features = _latest_features_from_live(live, history)

    assert features["BTC"]["latest_observed_at_ms"] == live_stamp
    assert features["BTC"]["history_observations"] == 30
    assert features["BTC"]["feature_source"].startswith("live_paired_market")


def test_historical_daily_event_samples_do_not_require_live_book_fields():
    day = 86_400_000
    rows = []
    for index in range(100):
        spread = (
            0.10 if index == 30
            else (0.001 if index < 30 and index % 2 else -0.001) if index < 30
            else 0.01
        )
        rows.append({
            "source_type": "historical_daily_candle_close",
            "base_asset": "BTC",
            "observed_at_ms": 1_700_000_000_000 + index * day,
            "signed_spread_100_ln": str(spread),
            "quality_pass": True,
        })

    samples, _ = _event_samples(rows, horizon_ms=day)

    assert samples
    assert samples[0]["outcome_timestamp_ms"] - samples[0]["origin_timestamp_ms"] == day



def test_forecast_validation_requires_cross_sectional_asset_coverage(tmp_path):
    day = 86_400_000
    historical = tmp_path / "daily.jsonl"
    live = tmp_path / "live.jsonl"
    output = tmp_path / "forecast.json"
    rows = []
    for index in range(120):
        spread = 0.20 if index % 8 == 0 else (0.01 if index % 2 else -0.01)
        rows.append({
            "source_type": "historical_daily_candle_close",
            "base_asset": "BTC",
            "observed_at_ms": 1_700_000_000_000 + index * day,
            "signed_spread_100_ln": str(spread),
            "quality_pass": True,
        })
    historical.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    live.write_text("", encoding="utf-8")

    report = build_report(
        live, output, historical_source=historical,
        now_ms=1_700_000_000_000 + 121 * day,
    )

    assert report["holdout_validated"] is False
    assert report["training_asset_count"] <= 1
    assert "insufficient distinct-asset coverage across training and holdout" in report["blockers"]



def test_holdout_calibration_uses_independent_block_means():
    from exchange_convergence.forecast_validation import _block_calibration_error

    holdout = [
        {"independent_block_id": 1, "z_bucket": "below_1.5", "outcome": "converged"},
        {"independent_block_id": 1, "z_bucket": "below_1.5", "outcome": "adverse"},
        {"independent_block_id": 2, "z_bucket": "below_1.5", "outcome": "converged"},
        {"independent_block_id": 2, "z_bucket": "below_1.5", "outcome": "converged"},
    ]
    error, details = _block_calibration_error(
        holdout,
        {"below_1.5": 0.75, "1.5_to_2": None, "2_to_3": None, "3_plus": None},
    )
    assert error == 0
    assert details["below_1.5"]["observed_block_mean_probability"] == 0.75
    assert details["below_1.5"]["holdout_block_count"] == 2


def test_refresh_current_candidate_features_preserves_holdout_and_updates_live_spread(tmp_path):
    import hashlib
    from exchange_convergence.forecast_validation import refresh_current_candidate_features

    now = 1_800_000_000_000
    day = 86_400_000
    historical = tmp_path / "daily.jsonl"
    live = tmp_path / "live.jsonl"
    forecast = tmp_path / "forecast.json"
    refresh_summary = tmp_path / "refresh-summary.json"
    historical_rows = [
        {
            "source_type": "historical_daily_candle_close",
            "base_asset": "BTC",
            "observed_at_ms": now - (index + 1) * day,
            "signed_spread_100_ln": str((index % 7 - 3) * 0.02),
            "quality_pass": True,
        }
        for index in range(35)
    ]
    live_spread = 0.35
    live_rows = [{
        "base_asset": "BTC",
        "observed_at_ms": now,
        "signed_spread_100_ln": str(live_spread),
        "bitget_mid": str(math.exp(live_spread / 100)),
        "mexc_mid": "1",
        "bitget_book_age_ms": 100,
        "mexc_book_age_ms": 200,
        "source_timestamp_skew_ms": 50,
        "quality_pass": True,
    }]
    historical.write_text(
        "".join(json.dumps(row) + "\n" for row in historical_rows), encoding="utf-8"
    )
    live.write_text(
        "".join(json.dumps(row) + "\n" for row in live_rows), encoding="utf-8"
    )
    refresh_summary.write_text(json.dumps({
        "selected_candidate_assets": ["BTC"],
        "diagnostics": [{
            "base_asset": "BTC",
            "status": "refreshed",
            "quality_pass": True,
            "funding_refresh_status": "complete",
        }],
    }), encoding="utf-8")
    report = {
        "status": "validated_walk_forward_forecast",
        "holdout_validated": True,
        "validated_at_ms": now - 10_000,
        "holdout_end_ms": now - 20_000,
        "training_scenario_stats_by_z_bucket": {
            bucket: {
                "conservative_convergence_probability": 0.6,
                "adverse_probability_conditional_on_failure": 0.5,
                "mean_convergence_delta": 0.3,
                "mean_adverse_delta": -0.1,
                "mean_other_delta": 0.02,
                "convergence_probability": 0.65,
            }
            for bucket in ("below_1.5", "1.5_to_2", "2_to_3", "3_plus")
        },
        "candidate_forecasts": {
            "BTC": {
                "latest_observed_at_ms": now - 5_000,
                "latest_signed_spread_100_ln": -0.1,
                "rich_venue": "mexc",
                "holdout_validated": True,
                "expected_gross_pnl_per_10_usdt_leg": 0.01,
            },
        },
    }
    hash_body = {
        key: value for key, value in report.items()
        if key not in {"report_sha256", "validated_at_ms"}
    }
    canonical = json.dumps(
        hash_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    report["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    forecast.write_text(json.dumps(report), encoding="utf-8")

    result = refresh_current_candidate_features(
        forecast_report=forecast,
        live_source=live,
        historical_source=historical,
        candidate_refresh_summary=refresh_summary,
        now_ms=now,
    )
    updated_report = json.loads(forecast.read_text())
    candidate = updated_report["candidate_forecasts"]["BTC"]
    assert result["updated_candidate_assets"] == ["BTC"]
    assert result["holdout_retrained"] is False
    assert candidate["latest_observed_at_ms"] == now
    assert candidate["latest_signed_spread_100_ln"] == live_spread
    assert candidate["rich_venue"] == "bitget"
    assert candidate["z_bucket"] == "3_plus"
    assert updated_report["validated_at_ms"] == now - 10_000
    hash_body = {
        key: value for key, value in updated_report.items()
        if key not in {"report_sha256", "validated_at_ms"}
    }
    canonical = json.dumps(
        hash_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == updated_report["report_sha256"]


def test_refresh_current_candidate_features_rejects_unvalidated_report(tmp_path):
    from exchange_convergence.forecast_validation import refresh_current_candidate_features
    import pytest

    report = tmp_path / "forecast.json"
    report.write_text(json.dumps({
        "status": "collecting_matured_independent_holdout_evidence",
        "holdout_validated": False,
        "candidate_forecasts": {},
    }))
    with pytest.raises(ValueError, match="requires a validated walk-forward report"):
        refresh_current_candidate_features(
            forecast_report=report,
            live_source=tmp_path / "live.jsonl",
            historical_source=tmp_path / "daily.jsonl",
            candidate_refresh_summary=tmp_path / "refresh.json",
            now_ms=1_800_000_000_000,
        )
