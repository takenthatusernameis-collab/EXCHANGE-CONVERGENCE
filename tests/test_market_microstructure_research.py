from __future__ import annotations

import csv
import json
from pathlib import Path

from exchange_convergence.execution_research import build_report
from exchange_convergence.funding_capture import _records


def test_bitget_funding_history_schema() -> None:
    rows = _records({
        "code": "00000",
        "data": {"resultList": [
            {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingRateTimestamp": "1000"}
        ]},
    }, "bitget")
    assert rows[0]["fundingRate"] == "0.0001"


def test_mexc_funding_history_schema() -> None:
    rows = _records({
        "success": True,
        "code": 0,
        "data": {"resultList": [
            {"symbol": "BTC_USDT", "fundingRate": "-0.0001", "settleTime": 1000}
        ]},
    }, "mexc")
    assert rows[0]["settleTime"] == 1000


def test_funding_capture_rejects_missing_result_list() -> None:
    import pytest
    with pytest.raises(ValueError, match="resultList"):
        _records({"code": "00000", "data": {}}, "bitget")


def _write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_execution_research_computes_immediate_cost_but_never_authorizes(tmp_path: Path) -> None:
    _write_csv(
        tmp_path / "venue_contract_inventory.csv",
        ["exchange", "symbol", "taker_fee_rate"],
        [
            {"exchange": "bitget", "symbol": "BTCUSDT", "taker_fee_rate": "0.0006"},
            {"exchange": "mexc", "symbol": "BTC_USDT", "taker_fee_rate": "0.0006"},
        ],
    )
    _write_csv(
        tmp_path / "common_universe.csv",
        ["base_asset", "bitget_symbol", "mexc_symbol"],
        [{"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"}],
    )
    now = 1_800_000_000_000
    snapshots = [
        {"exchange": "bitget", "symbol": "BTCUSDT", "received_timestamp_ms": now,
         "bids": [["101", "1", "1"]], "asks": [["102", "1", "1"]]},
        {"exchange": "mexc", "symbol": "BTC_USDT", "received_timestamp_ms": now,
         "bids": [["99", "1", "1"]], "asks": [["100", "1", "1"]]},
    ]
    (tmp_path / "depth_snapshots.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8"
    )
    report = build_report(tmp_path, tmp_path / "execution.json", now_ms=now)
    assert report["fully_evaluated_pairs"] == 1
    assert report["diagnostic_pairs"][0]["known_taker_fees_usdt"]
    assert report["diagnostic_pairs"][0]["complete_profitability_cost_model"] is False
    assert report["paper_entry_authorized"] is False


def test_execution_research_rejects_stale_books(tmp_path: Path) -> None:
    _write_csv(
        tmp_path / "venue_contract_inventory.csv",
        ["exchange", "symbol", "taker_fee_rate"],
        [
            {"exchange": "bitget", "symbol": "BTCUSDT", "taker_fee_rate": "0.0006"},
            {"exchange": "mexc", "symbol": "BTC_USDT", "taker_fee_rate": "0.0006"},
        ],
    )
    _write_csv(
        tmp_path / "common_universe.csv",
        ["base_asset", "bitget_symbol", "mexc_symbol"],
        [{"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"}],
    )
    stale = 1_800_000_000_000 - 130_000
    rows = [
        {"exchange": venue, "symbol": symbol, "received_timestamp_ms": stale,
         "bids": [["99", "1", "1"]], "asks": [["100", "1", "1"]]}
        for venue, symbol in [("bitget", "BTCUSDT"), ("mexc", "BTC_USDT")]
    ]
    (tmp_path / "depth_snapshots.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    report = build_report(tmp_path, tmp_path / "execution.json", now_ms=stale + 130_000)
    assert report["fully_evaluated_pairs"] == 0
    assert report["rejection_reasons"]["stale_or_future_depth_snapshot"] == 1


def test_execution_research_quarantines_extreme_price_scale_mismatch(tmp_path: Path) -> None:
    _write_csv(
        tmp_path / "venue_contract_inventory.csv",
        ["exchange", "symbol", "taker_fee_rate"],
        [
            {"exchange": "bitget", "symbol": "CATUSDT", "taker_fee_rate": "0.0006"},
            {"exchange": "mexc", "symbol": "CAT_USDT", "taker_fee_rate": "0.0006"},
        ],
    )
    _write_csv(
        tmp_path / "common_universe.csv",
        ["base_asset", "bitget_symbol", "mexc_symbol"],
        [{"base_asset": "CAT", "bitget_symbol": "CATUSDT", "mexc_symbol": "CAT_USDT"}],
    )
    now = 1_800_000_000_000
    rows = [
        {"exchange": "bitget", "symbol": "CATUSDT", "received_timestamp_ms": now,
         "bids": [["577", "1", "1"]], "asks": [["578", "1", "1"]]},
        {"exchange": "mexc", "symbol": "CAT_USDT", "received_timestamp_ms": now,
         "bids": [["0.000001", "1000000", "1000000"]], "asks": [["0.000002", "1000000", "1000000"]]},
    ]
    (tmp_path / "depth_snapshots.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    report = build_report(tmp_path, tmp_path / "execution.json", now_ms=now)
    assert report["fully_evaluated_pairs"] == 0
    assert report["rejection_reasons"]["contract_identity_or_price_scale_anomaly"] == 1


def test_bitget_current_funding_response_schema() -> None:
    rows = _records({
        "code": "00000",
        "data": [
            {"symbol": "BTCUSDT", "fundingRate": "0.0002", "fundingRateInterval": "8", "nextUpdate": "2000"}
        ],
    }, "bitget")
    assert rows[0]["nextUpdate"] == "2000"
