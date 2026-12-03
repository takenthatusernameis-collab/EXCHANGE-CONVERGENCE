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
