import csv
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from exchange_convergence.candidate_book_refresh import refresh_candidate_books
from exchange_convergence.models import BookLevel, Exchange, OrderBook


def _book(exchange, symbol, stamp, received, bid, ask):
    return OrderBook(
        exchange=exchange,
        symbol=symbol,
        exchange_timestamp_ms=stamp,
        received_timestamp_ms=received,
        bids=(BookLevel(Decimal(str(bid)), Decimal("10")),),
        asks=(BookLevel(Decimal(str(ask)), Decimal("10")),),
    )


class _Adapter:
    def __init__(self, symbol, book):
        self.symbol = symbol
        self.book = book

    def contracts(self):
        return (SimpleNamespace(symbol=self.symbol, base_asset="BTC"),)

    def depth(self, spec):
        assert spec.symbol == self.symbol
        return self.book, {}


def _fixtures(tmp_path, bitget_book, mexc_book):
    depth_dir = tmp_path / "depth"
    output_dir = tmp_path / "refresh"
    depth_dir.mkdir()
    with (depth_dir / "common_universe.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    (depth_dir / "depth_snapshots.jsonl").write_text("", encoding="utf-8")
    (depth_dir / "summary.json").write_text("{}", encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({"candidate_forecasts": {"BTC": {}}}), encoding="utf-8")
    now = 1_700_000_000_100
    clocks = {
        "bitget": SimpleNamespace(offset_ms=0, round_trip_ms=10, uncertainty_ms=5, to_local_time_ms=lambda x: x),
        "mexc": SimpleNamespace(offset_ms=0, round_trip_ms=12, uncertainty_ms=6, to_local_time_ms=lambda x: x),
    }
    result = refresh_candidate_books(
        forecast_report=forecast,
        depth_dir=depth_dir,
        output_dir=output_dir,
        bitget_adapter=_Adapter("BTCUSDT", bitget_book),
        mexc_adapter=_Adapter("BTC_USDT", mexc_book),
        clock_calibrations=clocks,
        now_ms=now,
    )
    return result, depth_dir, output_dir


def test_candidate_refresh_appends_fresh_books_and_research_feature(tmp_path: Path):
    now = 1_700_000_000_100
    bitget_book = _book(Exchange.BITGET, "BTCUSDT", now - 50, now - 20, "101", "101.02")
    mexc_book = _book(Exchange.MEXC, "BTC_USDT", now - 60, now - 10, "100", "100.02")
    result, depth_dir, output_dir = _fixtures(tmp_path, bitget_book, mexc_book)

    research = json.loads((output_dir / "research_observations.jsonl").read_text(encoding="utf-8"))
    snapshots = [json.loads(line) for line in (depth_dir / "depth_snapshots.jsonl").read_text(encoding="utf-8").splitlines()]
    summary = json.loads((depth_dir / "summary.json").read_text(encoding="utf-8"))
    assert result["refreshed_count"] == 1
    assert result["quality_pass_count"] == 1
    assert research["quality_pass"] is True
    assert research["observed_at_ms"] == now
    assert len(snapshots) == 2
    assert {row["exchange"] for row in snapshots} == {"bitget", "mexc"}
    assert summary["clock_calibrations"]["bitget"]["offset_ms"] == 0


def test_candidate_refresh_marks_excessive_source_skew_non_researchable(tmp_path: Path):
    now = 1_700_000_000_100
    bitget_book = _book(Exchange.BITGET, "BTCUSDT", now - 100, now - 20, "101", "101.02")
    mexc_book = _book(Exchange.MEXC, "BTC_USDT", now - 20_000, now - 10, "100", "100.02")
    result, _, output_dir = _fixtures(tmp_path, bitget_book, mexc_book)

    research = json.loads((output_dir / "research_observations.jsonl").read_text(encoding="utf-8"))
    assert result["quality_pass_count"] == 0
    assert research["quality_pass"] is False



class _MultiAdapter:
    def __init__(self, books):
        self.books = books

    def contracts(self):
        return tuple(SimpleNamespace(symbol=symbol, base_asset=symbol.replace("_", "").replace("USDT", "")) for symbol in self.books)

    def depth(self, spec):
        return self.books[spec.symbol], {}


def test_candidate_refresh_updates_all_shortlisted_assets_in_one_batch(tmp_path: Path):
    now = 1_700_000_000_100
    depth_dir = tmp_path / "depth"
    output_dir = tmp_path / "refresh"
    depth_dir.mkdir()
    with (depth_dir / "common_universe.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerows([
            {"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"},
            {"base_asset": "ETH", "bitget_symbol": "ETHUSDT", "mexc_symbol": "ETH_USDT"},
        ])
    (depth_dir / "depth_snapshots.jsonl").write_text("", encoding="utf-8")
    (depth_dir / "summary.json").write_text("{}", encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({"candidate_forecasts": {"BTC": {}, "ETH": {}}}), encoding="utf-8")
    bitget_books = {
        "BTCUSDT": _book(Exchange.BITGET, "BTCUSDT", now - 50, now - 20, "101", "101.02"),
        "ETHUSDT": _book(Exchange.BITGET, "ETHUSDT", now - 50, now - 20, "201", "201.02"),
    }
    mexc_books = {
        "BTC_USDT": _book(Exchange.MEXC, "BTC_USDT", now - 60, now - 10, "100", "100.02"),
        "ETH_USDT": _book(Exchange.MEXC, "ETH_USDT", now - 60, now - 10, "200", "200.02"),
    }
    clocks = {
        "bitget": SimpleNamespace(offset_ms=0, round_trip_ms=10, uncertainty_ms=5, to_local_time_ms=lambda x: x),
        "mexc": SimpleNamespace(offset_ms=0, round_trip_ms=12, uncertainty_ms=6, to_local_time_ms=lambda x: x),
    }
    result = refresh_candidate_books(
        forecast_report=forecast,
        depth_dir=depth_dir,
        output_dir=output_dir,
        bitget_adapter=_MultiAdapter(bitget_books),
        mexc_adapter=_MultiAdapter(mexc_books),
        clock_calibrations=clocks,
        now_ms=now,
    )
    snapshots = [json.loads(line) for line in (depth_dir / "depth_snapshots.jsonl").read_text().splitlines()]
    assert result["refreshed_count"] == 2
    assert result["quality_pass_count"] == 2
    assert {row["symbol"] for row in snapshots} == {"BTCUSDT", "BTC_USDT", "ETHUSDT", "ETH_USDT"}



def test_candidate_refresh_includes_open_position_and_appends_fresh_funding(tmp_path: Path):
    now = 1_700_000_000_100
    depth_dir = tmp_path / "depth"
    output_dir = tmp_path / "refresh"
    depth_dir.mkdir()
    with (depth_dir / "common_universe.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    (depth_dir / "depth_snapshots.jsonl").write_text("", encoding="utf-8")
    (depth_dir / "summary.json").write_text("{}", encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({"candidate_forecasts": {}}), encoding="utf-8")
    open_positions = tmp_path / "positions.jsonl"
    open_positions.write_text(json.dumps({
        "event": "paper_entry",
        "position_id": "open-btc",
        "symbol": "BTC",
        "rich_venue": "bitget",
        "timestamp_ms": now - 60_000,
        "entry_fills": {
            "rich_leg": {
                "side": "sell", "quantity_base": "0.1", "average_price": "100",
                "notional_usdt": "10", "top_of_book_price": "100",
            },
            "cheap_leg": {
                "side": "buy", "quantity_base": "0.1", "average_price": "100",
                "notional_usdt": "10", "top_of_book_price": "100",
            },
        },
        "entry_fees_by_venue_usdt": {"bitget": "0.001", "mexc": "0.001"},
        "frictions_usdt": {"entry_fees": "0.002"},
    }) + "\n", encoding="utf-8")
    bitget_book = _book(Exchange.BITGET, "BTCUSDT", now - 50, now - 20, "101", "101.02")
    mexc_book = _book(Exchange.MEXC, "BTC_USDT", now - 60, now - 10, "100", "100.02")

    class _Client:
        def get_json(self, path, params=None):
            if path == "/api/v2/mix/market/current-fund-rate":
                return {"code": "00000", "data": [{"fundingRate": "0.001", "nextUpdate": "1800003600000", "fundingRateInterval": "8"}]}
            return {"success": True, "code": 0, "data": {"fundingRate": "0.002", "nextSettleTime": "1800003600000", "collectCycle": "8"}}

    class _Adapter:
        def __init__(self, symbol, book):
            self.symbol, self.book, self.client = symbol, book, _Client()
        def contracts(self):
            return (SimpleNamespace(symbol=self.symbol, base_asset="BTC"),)
        def depth(self, spec):
            return self.book, {}

    funding_path = tmp_path / "funding" / "funding_observations.jsonl"
    result = refresh_candidate_books(
        forecast_report=forecast,
        depth_dir=depth_dir,
        output_dir=output_dir,
        bitget_adapter=_Adapter("BTCUSDT", bitget_book),
        mexc_adapter=_Adapter("BTC_USDT", mexc_book),
        clock_calibrations={
            "bitget": SimpleNamespace(offset_ms=0, round_trip_ms=10, uncertainty_ms=5, to_local_time_ms=lambda x: x),
            "mexc": SimpleNamespace(offset_ms=0, round_trip_ms=12, uncertainty_ms=6, to_local_time_ms=lambda x: x),
        },
        funding_observations_path=funding_path,
        open_positions_path=open_positions,
        now_ms=now,
    )
    funding_rows = [json.loads(line) for line in funding_path.read_text().splitlines()]
    assert result["candidate_count"] == 0
    assert result["open_position_assets"] == ["BTC"]
    assert result["requested_asset_count"] == 1
    assert result["funding_refresh_count"] == 2
    assert result["funding_refresh_complete"] is True
    assert {row["venue"] for row in funding_rows} == {"bitget", "mexc"}


def test_candidate_refresh_limits_work_to_highest_ranked_forecasts(tmp_path: Path):
    now = 1_700_000_000_100
    depth_dir = tmp_path / "depth"
    output_dir = tmp_path / "refresh"
    depth_dir.mkdir()
    universe = [
        ("BTC", "BTCUSDT", "BTC_USDT"),
        ("ETH", "ETHUSDT", "ETH_USDT"),
        ("SOL", "SOLUSDT", "SOL_USDT"),
    ]
    with (depth_dir / "common_universe.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerows([
            {"base_asset": asset, "bitget_symbol": bitget, "mexc_symbol": mexc}
            for asset, bitget, mexc in universe
        ])
    (depth_dir / "depth_snapshots.jsonl").write_text("", encoding="utf-8")
    (depth_dir / "summary.json").write_text("{}", encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "candidate_forecasts": {
            "BTC": {"expected_gross_pnl_per_10_usdt_leg": -0.1},
            "ETH": {"expected_gross_pnl_per_10_usdt_leg": 0.1},
            "SOL": {"expected_gross_pnl_per_10_usdt_leg": 0.2},
        },
    }), encoding="utf-8")
    bitget_books = {
        bitget: _book(Exchange.BITGET, bitget, now - 50, now - 20, "101", "101.02")
        for _, bitget, _ in universe
    }
    mexc_books = {
        mexc: _book(Exchange.MEXC, mexc, now - 60, now - 10, "100", "100.02")
        for _, _, mexc in universe
    }
    clocks = {
        "bitget": SimpleNamespace(offset_ms=0, round_trip_ms=10, uncertainty_ms=5, to_local_time_ms=lambda x: x),
        "mexc": SimpleNamespace(offset_ms=0, round_trip_ms=12, uncertainty_ms=6, to_local_time_ms=lambda x: x),
    }

    result = refresh_candidate_books(
        forecast_report=forecast,
        depth_dir=depth_dir,
        output_dir=output_dir,
        bitget_adapter=_MultiAdapter(bitget_books),
        mexc_adapter=_MultiAdapter(mexc_books),
        clock_calibrations=clocks,
        now_ms=now,
        max_execution_candidates=1,
    )

    snapshots = [
        json.loads(line)
        for line in (depth_dir / "depth_snapshots.jsonl").read_text().splitlines()
    ]
    assert result["candidate_count"] == 3
    assert result["requested_asset_count"] == 1
    assert result["selected_candidate_assets"] == ["SOL"]
    assert result["deferred_candidate_count"] == 2
    assert {row["symbol"] for row in snapshots} == {"SOLUSDT", "SOL_USDT"}
