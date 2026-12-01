import asyncio
from dataclasses import replace
from decimal import Decimal as D
import csv
import json

import pytest

from exchange_convergence.depth_capture import (
    DepthSnapshot,
    DepthState,
    Jsonl,
    Level,
    _qualifies,
    _run_periodic_sampler,
    _write_universe_files,
    parse_bitget_books15,
    parse_mexc_depth_full,
)
from exchange_convergence.models import ContractSpec, Exchange, QuantityUnit
from exchange_convergence.stream_capture import ClockCalibration
from exchange_convergence.universe import CommonContract, UniverseBuild


def make_pair():
    bitget = ContractSpec(
        exchange=Exchange.BITGET, symbol="BTCUSDT", base_asset="BTC",
        quote_asset="USDT", settle_asset="USDT", is_perpetual=True,
        is_linear=True, quantity_unit=QuantityUnit.BASE_ASSET,
        contract_size_base=D("1"), min_order_qty=D("0.001"),
        qty_step=D("0.001"), min_notional_usdt=D("5"), tick_size=D("0.1"),
        maker_fee_rate=D("0.0002"), taker_fee_rate=D("0.0006"), status="normal",
    )
    mexc = ContractSpec(
        exchange=Exchange.MEXC, symbol="BTC_USDT", base_asset="BTC",
        quote_asset="USDT", settle_asset="USDT", is_perpetual=True,
        is_linear=True, quantity_unit=QuantityUnit.CONTRACTS,
        contract_size_base=D("0.001"), min_order_qty=D("1"),
        qty_step=D("1"), min_notional_usdt=None, tick_size=D("0.1"),
        maker_fee_rate=D("0.0002"), taker_fee_rate=D("0.0006"), status="enabled",
    )
    return CommonContract("BTC", "USDT", "USDT", bitget, mexc)


def test_parse_bitget_classic_books15_snapshot():
    pair = make_pair()
    frame = {
        "event": "",
        "arg": {"instType": "USDT-FUTURES", "channel": "books15", "instId": "BTCUSDT"},
        "action": "snapshot",
        "ts": 1700000000100,
        "data": [{
            "asks": [["101", "2"], ["102", "3"]],
            "bids": [["100", "4"], ["99", "5"]],
            "ts": "1700000000090",
        }],
    }
    event, symbol, book, raw = parse_bitget_books15(
        json.dumps(frame), received_timestamp_ms=1700000000120,
        pair_by_symbol={"BTCUSDT": pair},
    )
    assert event == "depth"
    assert symbol == "BTCUSDT"
    assert book is not None
    assert book.asks[0].price == D("101")
    assert book.bids[0].quantity_base == D("4")
    assert book.exchange_timestamp_ms == 1700000000090


def test_parse_mexc_full_depth_converts_contracts_to_base():
    pair = make_pair()
    frame = {
        "channel": "push.depth.full",
        "symbol": "BTC_USDT",
        "ts": 1700000000100,
        "data": {
            "asks": [[101, 2000, 3], [102, 3000, 2]],
            "bids": [[100, 4000, 4], [99, 5000, 2]],
            "version": 12345,
        },
    }
    event, symbol, book, raw = parse_mexc_depth_full(
        json.dumps(frame), received_timestamp_ms=1700000000120,
        pair_by_symbol={"BTC_USDT": pair},
    )
    assert event == "depth"
    assert symbol == "BTC_USDT"
    assert book is not None
    assert book.bids[0].quantity_native == D("4000")
    assert book.bids[0].quantity_base == D("4.000")
    assert book.bids[0].notional_usdt == D("400.000")
    assert book.sequence == 12345
    assert book.exchange_timestamp_ms == 1700000000100


def test_mexc_depth_parser_rejects_missing_book_side():
    pair = make_pair()
    frame = {
        "channel": "push.depth.full",
        "symbol": "BTC_USDT",
        "ts": 1700000000100,
        "data": {"asks": [[101, 2]], "bids": [], "version": 1},
    }
    with pytest.raises(ValueError, match="depth side"):
        parse_mexc_depth_full(
            json.dumps(frame), received_timestamp_ms=1700000000120,
            pair_by_symbol={"BTC_USDT": pair},
        )


def test_bitget_depth_parser_ignores_subscription_ack():
    frame = {
        "event": "subscribe",
        "arg": {"instType": "USDT-FUTURES", "channel": "books15", "instId": "BTCUSDT"},
    }
    event, symbol, book, raw = parse_bitget_books15(
        json.dumps(frame), received_timestamp_ms=1700000000120,
        pair_by_symbol={"BTCUSDT": make_pair()},
    )
    assert event == "subscribe"
    assert symbol == "BTCUSDT"
    assert book is None


def test_parse_bitget_depth_heartbeat_without_json_error():
    event, symbol, book, raw = parse_bitget_books15(
        "pong", received_timestamp_ms=1700000000120,
        pair_by_symbol={"BTCUSDT": make_pair()},
    )
    assert event == "pong"
    assert book is None


def test_mexc_matching_engine_timestamp_takes_precedence_over_outer_timestamp():
    pair = make_pair()
    frame = {
        "channel": "push.depth.full",
        "symbol": "BTC_USDT",
        "ts": 1700000000100,
        "data": {
            "cts": 1700000000090,
            "asks": [[101, 2000, 3]],
            "bids": [[100, 4000, 4]],
            "version": 12345,
        },
    }
    _, _, book, _ = parse_mexc_depth_full(
        json.dumps(frame), received_timestamp_ms=1700000000120,
        pair_by_symbol={"BTC_USDT": pair},
    )
    assert book is not None
    assert book.exchange_timestamp_ms == 1700000000090



def test_strategy_universe_qualification_is_usdt_linear_perpetual_only():
    pair = make_pair()
    assert _qualifies(pair.bitget)
    assert _qualifies(pair.mexc)
    delivery = replace(pair.mexc, is_perpetual=False)
    inverse = replace(pair.mexc, is_linear=False)
    other_quote = replace(pair.mexc, quote_asset="USD", settle_asset="USD")
    assert not _qualifies(delivery)
    assert not _qualifies(inverse)
    assert not _qualifies(other_quote)


def test_inventory_export_contains_each_venue_listing_and_common_intersection(tmp_path):
    pair = make_pair()
    non_qualifying = replace(
        pair.bitget,
        symbol="BTCUSD",
        quote_asset="USD",
        settle_asset="USD",
    )
    universe = UniverseBuild(
        common=(pair,),
        unmatched_bitget=(),
        unmatched_mexc=(),
        ambiguous_keys=(),
    )
    _write_universe_files(
        tmp_path,
        bitget_contracts=(pair.bitget, non_qualifying),
        mexc_contracts=(pair.mexc,),
        mexc_country_contracts=(pair.mexc,),
        universe=universe,
        selected=(pair,),
    )
    with (tmp_path / "venue_contract_inventory.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        inventory = list(csv.DictReader(handle))
    assert len(inventory) == 3
    assert inventory[2]["country_overlay_present"] == "True"
    assert inventory[2]["country_overlay_status"] == "enabled"
    assert sum(
        row["qualified_usdt_linear_perpetual"] == "True" for row in inventory
    ) == 2
    nonqualifying_row = next(row for row in inventory if row["symbol"] == "BTCUSD")
    assert nonqualifying_row["qualification_or_matching_status"] == "quote_not_USDT"

    with (tmp_path / "common_universe.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        common = list(csv.DictReader(handle))
    assert len(common) == 1
    assert common[0]["selected_for_capture"] == "True"
    with (tmp_path / "mexc_country_contract_inventory.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        country = list(csv.DictReader(handle))
    assert len(country) == 1
    assert country[0]["present_in_global_catalog"] == "True"


def test_depth_screening_observations_are_minute_cadence_and_stale_books_are_flagged(
    tmp_path,
):
    pair = make_pair()
    timestamp = 1_700_000_000_000
    bitget_clock = ClockCalibration(
        Exchange.BITGET, timestamp, timestamp, timestamp
    )
    mexc_clock = ClockCalibration(
        Exchange.MEXC, timestamp, timestamp, timestamp
    )
    raw = Jsonl(tmp_path / "raw.jsonl")
    snapshots = Jsonl(tmp_path / "snapshots.jsonl")
    paired = Jsonl(tmp_path / "paired.jsonl")
    state = DepthState(
        pairs=(pair,),
        raw=raw,
        snapshots=snapshots,
        paired=paired,
        bitget_clock=bitget_clock,
        mexc_clock=mexc_clock,
        max_age_ms=120_000,
        max_skew_ms=60_000,
        observation_interval_ms=60_000,
    )
    bitget_book = DepthSnapshot(
        Exchange.BITGET,
        "BTCUSDT",
        bids=(Level(D("100"), D("1"), D("1"), D("100")),),
        asks=(Level(D("101"), D("1"), D("1"), D("101")),),
        exchange_timestamp_ms=timestamp,
        received_timestamp_ms=timestamp + 100,
        sequence=10,
        action="snapshot",
    )
    mexc_book = DepthSnapshot(
        Exchange.MEXC,
        "BTC_USDT",
        bids=(Level(D("100"), D("1000"), D("1"), D("100")),),
        asks=(Level(D("101"), D("1000"), D("1"), D("101")),),
        exchange_timestamp_ms=timestamp + 200,
        received_timestamp_ms=timestamp + 300,
        sequence=20,
        action="push.depth.full",
    )
    try:
        state.record(
            Exchange.BITGET, "depth", "BTCUSDT", timestamp + 100,
            "raw-bitget", bitget_book,
        )
        state.record(
            Exchange.MEXC, "depth", "BTC_USDT", timestamp + 300,
            "raw-mexc", mexc_book,
        )
        state.emit_due(timestamp + 1_000)
        state.emit_due(timestamp + 30_000)
        state.emit_due(timestamp + 61_000)
        state.emit_due(timestamp + 122_000)
    finally:
        raw.close()
        snapshots.close()
        paired.close()

    rows = [
        json.loads(line)
        for line in (tmp_path / "paired.jsonl").read_text().splitlines()
    ]
    assert len(rows) == 3
    assert rows[0]["data_quality_pass"] is True
    assert rows[1]["data_quality_pass"] is True
    assert rows[2]["data_quality_pass"] is False
    assert "bitget_screening_book_age_outside_tolerance" in rows[2]["data_quality_reasons"]
    assert "mexc_screening_book_age_outside_tolerance" in rows[2]["data_quality_reasons"]



def test_mexc_depth_subscription_ack_is_counted_without_symbol(tmp_path):
    pair = make_pair()
    timestamp = 1_700_000_000_000
    raw = Jsonl(tmp_path / "raw.jsonl")
    snapshots = Jsonl(tmp_path / "snapshots.jsonl")
    paired = Jsonl(tmp_path / "paired.jsonl")
    state = DepthState(
        pairs=(pair,),
        raw=raw,
        snapshots=snapshots,
        paired=paired,
        bitget_clock=ClockCalibration(
            Exchange.BITGET, timestamp, timestamp, timestamp
        ),
        mexc_clock=ClockCalibration(
            Exchange.MEXC, timestamp, timestamp, timestamp
        ),
        max_age_ms=120_000,
        max_skew_ms=60_000,
        observation_interval_ms=60_000,
    )
    try:
        # MEXC's documented rs.sub.depth.full success response has no symbol.
        state.record(
            Exchange.MEXC,
            "rs.sub.depth.full",
            "",
            timestamp,
            '{"channel":"rs.sub.depth.full","data":"success","ts":"1700000000000"}',
            None,
        )
        summary = state.summary()
    finally:
        raw.close()
        snapshots.close()
        paired.close()

    assert summary["mexc_subscription_ack_frames"] == 1
    assert summary["mexc_observed_depth_symbols"] == []
    assert summary["bitget_no_depth_snapshot_symbols"] == ["BTC"]
    assert summary["mexc_no_depth_snapshot_symbols"] == ["BTC"]
    assert summary["no_paired_depth_snapshot_symbols"] == ["BTC"]
    assert summary["selected_pair_count"] == 1


def test_periodic_sampler_never_sleeps_past_capture_deadline():
    class Recorder:
        def __init__(self):
            self.calls = 0

        def emit_due(self, timestamp_ms):
            self.calls += 1

    async def scenario():
        loop = asyncio.get_running_loop()
        recorder = Recorder()
        started = loop.time()
        await _run_periodic_sampler(
            recorder,
            deadline=started + 0.025,
            observation_interval_ms=1_000,
        )
        return loop.time() - started, recorder.calls

    elapsed, calls = asyncio.run(scenario())
    assert elapsed < 0.2
    assert calls == 0
