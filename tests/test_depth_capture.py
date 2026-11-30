from decimal import Decimal as D
import json

import pytest

from exchange_convergence.depth_capture import (
    parse_bitget_books15,
    parse_mexc_depth_full,
)
from exchange_convergence.models import ContractSpec, Exchange, QuantityUnit
from exchange_convergence.universe import CommonContract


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
