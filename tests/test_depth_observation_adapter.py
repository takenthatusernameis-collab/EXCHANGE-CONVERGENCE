import json
from pathlib import Path

from exchange_convergence.depth_observation_adapter import adapt_rows


def test_depth_observation_adapter_maps_fresh_paired_quotes_to_research_schema(tmp_path: Path):
    source = tmp_path / "paired.jsonl"
    output = tmp_path / "research.jsonl"
    source.write_text(json.dumps({
        "observed_at_local_ms": 1_700_000_000_000,
        "base_asset": "btc",
        "bitget_symbol": "BTCUSDT",
        "mexc_symbol": "BTC_USDT",
        "bitget_best_bid": "102",
        "bitget_best_ask": "102.02",
        "mexc_best_bid": "100",
        "mexc_best_ask": "100.02",
        "bitget_quote_age_ms": 500,
        "mexc_quote_age_ms": 700,
        "source_timestamp_skew_ms": 300,
        "data_quality_pass": True,
        "bitget_sequence": 100,
        "mexc_version": 200,
    }) + "\n", encoding="utf-8")

    result = adapt_rows(source, output)
    row = json.loads(output.read_text(encoding="utf-8"))

    assert result == {"accepted": 1, "rejected": 0}
    assert row["base_asset"] == "BTC"
    assert row["quality_pass"] is True
    assert row["observed_at_ms"] == 1_700_000_000_000
    assert float(row["signed_spread_100_ln"]) > 0
    assert row["bitget_book_age_ms"] == 500
    assert row["mexc_book_age_ms"] == 700


def test_depth_observation_adapter_preserves_failed_quality_as_non_researchable(tmp_path: Path):
    source = tmp_path / "paired.jsonl"
    output = tmp_path / "research.jsonl"
    source.write_text(json.dumps({
        "observed_at_local_ms": 1_700_000_000_000,
        "base_asset": "BTC",
        "bitget_best_bid": "102",
        "bitget_best_ask": "102.02",
        "mexc_best_bid": "100",
        "mexc_best_ask": "100.02",
        "bitget_quote_age_ms": 30_000,
        "mexc_quote_age_ms": 700,
        "source_timestamp_skew_ms": 300,
        "data_quality_pass": False,
    }) + "\n", encoding="utf-8")

    result = adapt_rows(source, output)
    row = json.loads(output.read_text(encoding="utf-8"))

    assert result == {"accepted": 1, "rejected": 0}
    assert row["quality_pass"] is False


def test_depth_observation_adapter_rejects_crossed_or_malformed_quotes(tmp_path: Path):
    source = tmp_path / "paired.jsonl"
    output = tmp_path / "research.jsonl"
    source.write_text(json.dumps({
        "observed_at_local_ms": 1_700_000_000_000,
        "base_asset": "BTC",
        "bitget_best_bid": "102.02",
        "bitget_best_ask": "102",
        "mexc_best_bid": "100",
        "mexc_best_ask": "100.02",
        "bitget_quote_age_ms": 500,
        "mexc_quote_age_ms": 700,
        "source_timestamp_skew_ms": 300,
        "data_quality_pass": True,
    }) + "\n", encoding="utf-8")

    result = adapt_rows(source, output)

    assert result == {"accepted": 0, "rejected": 1}
