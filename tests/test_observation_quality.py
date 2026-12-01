from exchange_convergence.observation_quality import screen_research_observations


def _row(asset, stamp, spread, *, age=1000, skew=500, bmid=None):
    import math
    ratio = math.exp(spread / 100) if bmid is None else bmid
    return {
        "base_asset": asset,
        "observed_at_ms": stamp,
        "signed_spread_100_ln": str(spread),
        "bitget_mid": str(ratio),
        "mexc_mid": "1",
        "bitget_book_age_ms": age,
        "mexc_book_age_ms": 1200,
        "source_timestamp_skew_ms": skew,
        "quality_pass": True,
    }


def test_legacy_research_rows_are_rescreened_for_freshness_and_price_scale():
    rows = [
        _row("BTC", 1000, 0.1),
        _row("STALE", 1000, 0.1, age=15_001),
        _row("SKEW", 1000, 0.1, skew=10_001),
        _row("CAT", 1000, 1000, bmid=579 / 0.0000014),
    ]
    accepted, rejected = screen_research_observations(rows)
    assert [row["base_asset"] for row in accepted] == ["BTC"]
    assert rejected["book_age_above_research_limit"] == 1
    assert rejected["cross_venue_source_skew_above_research_limit"] == 1
    assert rejected["contract_identity_or_price_scale_anomaly"] == 1


def test_legacy_research_rows_are_rescreened_for_robust_spread_outliers():
    stamp = 2000
    rows = [_row(f"A{i}", stamp + i * 1000, 0.1) for i in range(39)]
    rows.append(_row("ACE", stamp + 39 * 1000, 13.7))
    accepted, rejected = screen_research_observations(rows)
    assert len(accepted) == 39
    assert rejected["cross_sectional_spread_outlier_review_required"] == 1



def test_research_quality_collapses_exact_duplicate_asset_timestamp():
    row = _row("BTC", 3000, 0.1)
    accepted, rejected = screen_research_observations([row, dict(row)])
    assert len(accepted) == 1
    assert rejected["exact_duplicate_rows_collapsed"] == 1


def test_research_quality_rejects_conflicting_duplicate_asset_timestamp():
    row = _row("BTC", 4000, 0.1)
    conflict = _row("BTC", 4000, 0.2)
    accepted, rejected = screen_research_observations([row, conflict])
    assert accepted == []
    assert rejected["conflicting_duplicate_asset_timestamp"] == 1
