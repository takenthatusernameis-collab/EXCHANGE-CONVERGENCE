import json
from decimal import Decimal as D

import pytest

from exchange_convergence.models import Exchange
from exchange_convergence.orderbook import IncrementalOrderBook
from exchange_convergence.depth_protocols import (
    BookProtocolError,
    parse_bitget_uta_books,
    parse_mexc_depth_update,
    parse_mexc_depth_full_protobuf,
    parse_mexc_rest_depth_snapshot,
    parse_mexc_depth_commits,
    select_mexc_commit_bridge,
)


def bitget_message(action, seq, pseq, bids, asks):
    return json.dumps({
        "action": action,
        "arg": {
            "instType": "usdt-futures",
            "topic": "books",
            "symbol": "BTCUSDT",
        },
        "data": [{
            "b": bids,
            "a": asks,
            "seq": str(seq),
            "pseq": str(pseq),
            "ts": "1700000000000",
        }],
        "ts": "1700000000001",
    })


def test_parse_and_apply_bitget_uta_snapshot_then_incremental_update():
    snapshot = parse_bitget_uta_books(
        bitget_message("snapshot", 100, 90, [["100.00", "2.0"]], [["101", "3"]]),
        expected_symbol="BTCUSDT",
        received_timestamp_ms=1700000000010,
    )
    assert snapshot is not None
    assert snapshot.action == "snapshot"
    book = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    snapshot.apply_to(book)

    update = parse_bitget_uta_books(
        bitget_message("update", 101, 100, [["100.00", "4.0"]], []),
        expected_symbol="BTCUSDT",
        received_timestamp_ms=1700000000020,
    )
    assert update is not None
    update.apply_to(book)
    assert book.last_sequence == 101
    assert book.bids[D("100.00")].quantity == D("4.0")


def test_bitget_subscription_ack_is_not_a_book_frame():
    frame = parse_bitget_uta_books(
        json.dumps({"event": "subscribe", "arg": {"topic": "books"}}),
        expected_symbol="BTCUSDT",
        received_timestamp_ms=1000,
    )
    assert frame is None


def test_bitget_parser_rejects_classic_schema_and_wrong_symbol():
    classic = {
        "action": "snapshot",
        "arg": {"instType": "USDT-FUTURES", "channel": "books15", "instId": "BTCUSDT"},
        "data": [],
    }
    with pytest.raises(BookProtocolError, match="wrong_instrument_type|wrong_topic"):
        parse_bitget_uta_books(
            json.dumps(classic), expected_symbol="BTCUSDT", received_timestamp_ms=1000
        )

    wrong = json.loads(bitget_message("snapshot", 1, 0, [["100", "1"]], [["101", "1"]]))
    wrong["arg"]["symbol"] = "ETHUSDT"
    with pytest.raises(BookProtocolError, match="unexpected_symbol"):
        parse_bitget_uta_books(
            json.dumps(wrong), expected_symbol="BTCUSDT", received_timestamp_ms=1000
        )


def test_bitget_parser_requires_sequence_and_valid_action():
    payload = json.loads(bitget_message("snapshot", 100, 90, [["100", "1"]], [["101", "1"]]))
    del payload["data"][0]["pseq"]
    with pytest.raises(BookProtocolError, match="invalid_pseq"):
        parse_bitget_uta_books(
            json.dumps(payload), expected_symbol="BTCUSDT", received_timestamp_ms=1000
        )
    payload["data"][0]["pseq"] = 90
    payload["action"] = "heartbeat"
    with pytest.raises(BookProtocolError, match="invalid_book_action"):
        parse_bitget_uta_books(
            json.dumps(payload), expected_symbol="BTCUSDT", received_timestamp_ms=1000
        )


def test_mexc_rest_snapshot_and_incremental_update_apply_with_contract_size():
    snapshot = parse_mexc_rest_depth_snapshot(
        {
            "success": True,
            "data": {
                "asks": [[101, 10, 2]],
                "bids": [[100, 20, 3]],
                "version": 500,
                "timestamp": 1700000000000,
            },
        },
        expected_symbol="BTC_USDT",
        received_timestamp_ms=1700000000010,
    )
    book = IncrementalOrderBook(
        Exchange.MEXC, "BTC_USDT", contract_size_base=D("0.001")
    )
    snapshot.apply_to(book)
    update = parse_mexc_depth_update(
        json.dumps({
            "channel": "push.depth",
            "symbol": "BTC_USDT",
            "data": {
                "asks": [[101, 0, 0], [102, 15, 1]],
                "bids": [[100, 25, 4]],
                "version": 501,
            },
            "ts": 1700000000100,
        }),
        expected_symbol="BTC_USDT",
        received_timestamp_ms=1700000000110,
    )
    assert update is not None
    update.apply_to(book)
    normalized = book.to_order_book()
    assert book.last_version == 501
    assert normalized.bids[0].quantity_base == D("0.025")
    assert normalized.asks[0].price == D("102")
    assert normalized.asks[0].quantity_base == D("0.015")


def test_mexc_ack_and_protocol_errors_are_explicit():
    ack = parse_mexc_depth_update(
        json.dumps({"channel": "rs.sub.depth", "data": "success"}),
        expected_symbol="BTC_USDT",
        received_timestamp_ms=1000,
    )
    assert ack is None
    pong = parse_mexc_depth_update(
        json.dumps({"channel": "pong", "data": 1700000000000}),
        expected_symbol="BTC_USDT", received_timestamp_ms=1000,
    )
    assert pong is None
    with pytest.raises(BookProtocolError, match="wrong_channel"):
        parse_mexc_depth_update(
            json.dumps({"channel": "push.depth.full", "symbol": "BTC_USDT", "data": {}}),
            expected_symbol="BTC_USDT",
            received_timestamp_ms=1000,
        )
    with pytest.raises(BookProtocolError, match="subscription_error"):
        parse_mexc_depth_update(
            json.dumps({"channel": "rs.error", "data": "bad symbol"}),
            expected_symbol="BTC_USDT",
            received_timestamp_ms=1000,
        )


def test_mexc_parser_rejects_wrong_symbol_and_missing_version():
    payload = {
        "channel": "push.depth",
        "symbol": "ETH_USDT",
        "data": {"bids": [], "asks": [], "version": 2},
        "ts": 1000,
    }
    with pytest.raises(BookProtocolError, match="unexpected_symbol"):
        parse_mexc_depth_update(
            json.dumps(payload), expected_symbol="BTC_USDT", received_timestamp_ms=1000
        )
    payload["symbol"] = "BTC_USDT"
    del payload["data"]["version"]
    with pytest.raises(BookProtocolError, match="invalid_version"):
        parse_mexc_depth_update(
            json.dumps(payload), expected_symbol="BTC_USDT", received_timestamp_ms=1000
        )


def test_bitget_parser_rejects_fractional_sequence_values():
    payload = json.loads(
        bitget_message("snapshot", 100, 90, [["100", "1"]], [["101", "1"]])
    )
    payload["data"][0]["seq"] = 100.5
    with pytest.raises(BookProtocolError, match="invalid_seq"):
        parse_bitget_uta_books(
            json.dumps(payload), expected_symbol="BTCUSDT", received_timestamp_ms=1000
        )


def test_mexc_depth_commits_are_sorted_and_duplicate_versions_rejected():
    payload = {
        "success": True,
        "data": [
            {"version": 12, "bids": [], "asks": [[102, 3, 1]]},
            {"version": 11, "bids": [[100, 2, 1]], "asks": []},
        ],
    }
    frames = parse_mexc_depth_commits(
        payload,
        expected_symbol="BTC_USDT",
        timestamp_ms=1000,
        received_timestamp_ms=1010,
    )
    assert [frame.version for frame in frames] == [11, 12]
    payload["data"].append({"version": 12, "bids": [], "asks": []})
    with pytest.raises(BookProtocolError, match="duplicate_mexc_depth_commit_version"):
        parse_mexc_depth_commits(
            payload,
            expected_symbol="BTC_USDT",
            timestamp_ms=1000,
            received_timestamp_ms=1010,
        )


def test_mexc_commit_bridge_requires_every_intermediate_version():
    commits = parse_mexc_depth_commits(
        {
            "success": True,
            "data": [
                {"version": 13, "bids": [], "asks": []},
                {"version": 11, "bids": [], "asks": []},
                {"version": 12, "bids": [], "asks": []},
            ],
        },
        expected_symbol="BTC_USDT",
        timestamp_ms=1000,
        received_timestamp_ms=1010,
    )
    bridge = select_mexc_commit_bridge(
        commits, current_version=10, observed_version=14
    )
    assert [frame.version for frame in bridge] == [11, 12, 13]
    with pytest.raises(BookProtocolError, match="do_not_bridge_gap"):
        select_mexc_commit_bridge(
            commits[:1], current_version=10, observed_version=14
        )


def test_bitget_multiplexed_parser_returns_actual_symbol():
    frame = parse_bitget_uta_books(
        json.dumps({
            "arg": {"instType": "usdt-futures", "topic": "books", "symbol": "ETHUSDT"},
            "action": "snapshot",
            "data": [{"ts": 1700000000000, "seq": 10, "pseq": 9,
                      "b": [["100", "2"]], "a": [["101", "3"]]}],
        }),
        expected_symbol=None,
        received_timestamp_ms=1700000000001,
    )
    assert frame is not None
    assert frame.symbol == "ETHUSDT"


def test_mexc_multiplexed_parser_returns_actual_symbol():
    frame = parse_mexc_depth_update(
        json.dumps({
            "channel": "push.depth",
            "symbol": "ETH_USDT",
            "data": {"version": 11, "cts": 1700000000000,
                     "bids": [["100", "2"]], "asks": []},
        }),
        expected_symbol=None,
        received_timestamp_ms=1700000000001,
    )
    assert frame is not None
    assert frame.symbol == "ETH_USDT"



def _pb_varint(value: int) -> bytes:
    output = bytearray()
    while value > 0x7F:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def _pb_uint(field: int, value: int) -> bytes:
    return _pb_varint(field << 3) + _pb_varint(value)


def _pb_bytes(field: int, value: bytes) -> bytes:
    return _pb_varint((field << 3) | 2) + _pb_varint(len(value)) + value


def _pb_depth_item(price: str, volume: str) -> bytes:
    return _pb_bytes(1, price.encode()) + _pb_bytes(2, volume.encode())


def _pb_wrapper(symbol: str, channel: str, timestamp: int, data_field: int, data: bytes) -> bytes:
    return (
        _pb_bytes(1, symbol.encode())
        + _pb_bytes(2, channel.encode())
        + _pb_uint(3, timestamp)
        + _pb_bytes(data_field, data)
    )


def test_mexc_protobuf_incremental_depth_wrapper_decodes_and_applies():
    timestamp = 1_700_000_000_000
    depth_merge = (
        _pb_bytes(1, _pb_depth_item("101", "2"))
        + _pb_bytes(2, _pb_depth_item("100", "3"))
        + _pb_uint(3, 500)
        + _pb_uint(4, 501)
        + _pb_uint(5, timestamp)
        + _pb_uint(6, timestamp)
    )
    frame = parse_mexc_depth_update(
        _pb_wrapper("BTC_USDT", "push.depth", timestamp, 2016, depth_merge),
        expected_symbol="BTC_USDT",
        received_timestamp_ms=timestamp + 10,
    )
    assert frame is not None
    assert frame.action == "update"
    assert frame.begin_version == 500
    assert frame.version == 501
    assert frame.asks == (("101", "2"),)
    assert frame.bids == (("100", "3"),)
    assert frame.timestamp_ms == timestamp

    book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
    snapshot = parse_mexc_rest_depth_snapshot(
        {
            "data": {
                "symbol": "BTC_USDT", "version": 499, "timestamp": timestamp,
                "bids": [["99", "1"]], "asks": [["102", "1"]],
            }
        },
        expected_symbol="BTC_USDT",
        received_timestamp_ms=timestamp + 1,
    )
    snapshot.apply_to(book)
    frame.apply_to(book)
    assert book.last_version == 501


def test_mexc_protobuf_full_depth_wrapper_decodes_snapshot():
    timestamp = 1_700_000_000_000
    depth_info = (
        _pb_bytes(1, _pb_depth_item("101", "2"))
        + _pb_bytes(2, _pb_depth_item("100", "3"))
        + _pb_uint(3, 501)
        + _pb_uint(4, timestamp)
    )
    frame = parse_mexc_depth_full_protobuf(
        _pb_wrapper("BTC_USDT", "push.depth.full", timestamp, 2015, depth_info),
        expected_symbol="BTC_USDT",
        received_timestamp_ms=timestamp + 10,
    )
    assert frame.action == "snapshot"
    assert frame.version == 501
    assert frame.asks == (("101", "2"),)
    assert frame.bids == (("100", "3"),)
    assert frame.timestamp_ms == timestamp


def test_mexc_protobuf_wrapper_rejects_missing_symbol_or_wrong_payload():
    timestamp = 1_700_000_000_000
    depth_merge = (
        _pb_uint(3, 500) + _pb_uint(4, 501)
        + _pb_uint(5, timestamp) + _pb_uint(6, timestamp)
    )
    with pytest.raises(BookProtocolError, match="missing_identity_or_payload"):
        parse_mexc_depth_update(
            _pb_wrapper("", "push.depth", timestamp, 2016, depth_merge),
            expected_symbol=None,
            received_timestamp_ms=timestamp + 1,
        )



def test_mexc_protobuf_depth_info_incremental_variant_is_supported():
    timestamp = 1_700_000_000_000
    depth_info = (
        _pb_bytes(1, _pb_depth_item("101", "2"))
        + _pb_bytes(2, _pb_depth_item("100", "3"))
        + _pb_uint(3, 501)
        + _pb_uint(4, timestamp)
    )
    frame = parse_mexc_depth_update(
        _pb_wrapper("BTC_USDT", "push.depth", timestamp, 2015, depth_info),
        expected_symbol="BTC_USDT",
        received_timestamp_ms=timestamp + 10,
    )
    assert frame is not None
    assert frame.version == 501
    assert frame.begin_version is None
    assert frame.asks == (("101", "2"),)
    assert frame.bids == (("100", "3"),)
