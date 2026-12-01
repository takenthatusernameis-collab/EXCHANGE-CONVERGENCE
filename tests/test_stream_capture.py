from decimal import Decimal as D
import json

import pytest

from exchange_convergence.models import ContractSpec, Exchange, QuantityUnit
from exchange_convergence.stream_capture import (
    CaptureState,
    ClockCalibration,
    JsonlWriter,
    LiveQuote,
    parse_bitget_ticker_frame,
    parse_mexc_ticker_frame,
    parse_mexc_tickers_frame,
)


def make_pair():
    bitget = ContractSpec(
        exchange=Exchange.BITGET,
        symbol="BTCUSDT",
        base_asset="BTC",
        quote_asset="USDT",
        settle_asset="USDT",
        is_perpetual=True,
        is_linear=True,
        quantity_unit=QuantityUnit.BASE_ASSET,
        contract_size_base=D("1"),
        min_order_qty=D("0.001"),
        qty_step=D("0.001"),
        min_notional_usdt=D("5"),
        tick_size=D("0.1"),
        maker_fee_rate=D("0.0002"),
        taker_fee_rate=D("0.0006"),
        status="normal",
    )
    mexc = ContractSpec(
        exchange=Exchange.MEXC,
        symbol="BTC_USDT",
        base_asset="BTC",
        quote_asset="USDT",
        settle_asset="USDT",
        is_perpetual=True,
        is_linear=True,
        quantity_unit=QuantityUnit.CONTRACTS,
        contract_size_base=D("0.001"),
        min_order_qty=D("1"),
        qty_step=D("1"),
        min_notional_usdt=None,
        tick_size=D("0.1"),
        maker_fee_rate=D("0.0002"),
        taker_fee_rate=D("0.0006"),
        status="enabled",
    )
    from exchange_convergence.universe import CommonContract
    return CommonContract("BTC", "USDT", "USDT", bitget, mexc)


def test_parse_bitget_futures_ticker_snapshot():
    frame = {
        "action": "snapshot",
        "arg": {
            "instType": "usdt-futures",
            "topic": "ticker",
            "symbol": "BTCUSDT",
        },
        "ts": 1700000000000,
        "data": [
            {
                "bid1Price": "100",
                "ask1Price": "101",
                "lastPrice": "100.5",
                "turnover24h": "123456",
            }
        ],
    }
    parsed = parse_bitget_ticker_frame(
        json.dumps(frame), received_timestamp_ms=1700000000025
    )
    assert parsed.event_type == "snapshot"
    assert parsed.quote is not None
    assert parsed.quote.exchange is Exchange.BITGET
    assert parsed.quote.symbol == "BTCUSDT"
    assert parsed.quote.mid == D("100.5")
    assert parsed.quote.exchange_timestamp_ms == 1700000000000
    assert parsed.quote.received_timestamp_ms == 1700000000025


def test_parse_mexc_ticker_push():
    frame = {
        "channel": "push.ticker",
        "symbol": "BTC_USDT",
        "ts": 1700000000020,
        "data": {
            "symbol": "BTC_USDT",
            "bid1": 100,
            "ask1": 101,
            "lastPrice": 100.5,
            "timestamp": 1700000000000,
        },
    }
    parsed = parse_mexc_ticker_frame(
        json.dumps(frame), received_timestamp_ms=1700000000050
    )
    assert parsed.event_type == "push.ticker"
    assert parsed.quote is not None
    assert parsed.quote.exchange is Exchange.MEXC
    assert parsed.quote.symbol == "BTC_USDT"
    assert parsed.quote.mid == D("100.5")
    assert parsed.quote.exchange_timestamp_ms == 1700000000000


def test_parse_bitget_heartbeat():
    parsed = parse_bitget_ticker_frame("pong", received_timestamp_ms=1700000000000)
    assert parsed.event_type == "pong"
    assert parsed.quote is None


def test_ticker_parsers_reject_invalid_or_crossed_prices():
    frame = {
        "channel": "push.ticker",
        "symbol": "BTC_USDT",
        "data": {
            "bid1": "101",
            "ask1": "100",
            "timestamp": 1700000000000,
        },
    }
    with pytest.raises(ValueError, match="crossed"):
        parse_mexc_ticker_frame(
            json.dumps(frame), received_timestamp_ms=1700000000050
        )


def test_pair_tracker_emits_only_after_both_venue_quotes_are_available(tmp_path):
    pair = make_pair()
    raw_writer = JsonlWriter(tmp_path / "raw.jsonl")
    pair_writer = JsonlWriter(tmp_path / "paired.jsonl")
    state = CaptureState(
        pairs=(pair,),
        raw_writer=raw_writer,
        pair_writer=pair_writer,
        max_source_skew_ms=1500,
        max_receive_skew_ms=1500,
        max_quote_age_ms=1500,
        observation_interval_ms=60_000,
        bitget_clock=ClockCalibration(
            Exchange.BITGET,
            server_time_ms=1700000000000,
            local_before_ms=1700000000000,
            local_after_ms=1700000000000,
        ),
        mexc_clock=ClockCalibration(
            Exchange.MEXC,
            server_time_ms=1700000000000,
            local_before_ms=1700000000000,
            local_after_ms=1700000000000,
        ),
    )
    try:
        bitget_quote = LiveQuote(
            exchange=Exchange.BITGET,
            symbol="BTCUSDT",
            bid=D("101"),
            ask=D("102"),
            last=D("101.5"),
            exchange_timestamp_ms=1700000000000,
            received_timestamp_ms=1700000000050,
        )
        mexc_quote = LiveQuote(
            exchange=Exchange.MEXC,
            symbol="BTC_USDT",
            bid=D("99"),
            ask=D("100"),
            last=D("99.5"),
            exchange_timestamp_ms=1700000000100,
            received_timestamp_ms=1700000000150,
        )
        state.record_quote(
            quote=bitget_quote, connection_id="b-1", raw_payload={"test": "bitget"}
        )
        assert state.stats["paired_observations"] == 0
        state.record_quote(
            quote=mexc_quote, connection_id="m-1", raw_payload={"test": "mexc"}
        )
    finally:
        raw_writer.close()
        pair_writer.close()

    rows = [json.loads(line) for line in (tmp_path / "paired.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["richer_venue"] == "bitget"
    assert rows[0]["data_quality_pass"] is True
    assert D(rows[0]["signed_log_mid_spread_pct"]) > 0
    assert D(rows[0]["gross_executable_entry_edge_pct"]) == D("1")


def test_parse_bitget_classic_v2_ticker_payload():
    frame = {
        "data": [
            {
                "instId": "BTCUSDT",
                "lastPr": "100.5",
                "bidPr": "100",
                "askPr": "101",
                "bidSz": "5",
                "askSz": "4",
                "quoteVolume": "123456",
                "ts": "1700000000000",
            }
        ],
        "arg": {
            "instType": "USDT-FUTURES",
            "instId": "BTCUSDT",
            "channel": "ticker",
        },
        "action": "snapshot",
        "ts": 1700000000020,
    }
    parsed = parse_bitget_ticker_frame(
        json.dumps(frame), received_timestamp_ms=1700000000050
    )
    assert parsed.quote is not None
    assert parsed.quote.symbol == "BTCUSDT"
    assert parsed.quote.bid == D("100")
    assert parsed.quote.ask == D("101")
    assert parsed.quote.exchange_timestamp_ms == 1700000000000


def test_clock_calibration_normalizes_different_exchange_server_clocks():
    bitget = ClockCalibration(
        Exchange.BITGET,
        server_time_ms=1_000,
        local_before_ms=1_000,
        local_after_ms=1_010,
    )
    mexc = ClockCalibration(
        Exchange.MEXC,
        server_time_ms=500,
        local_before_ms=1_000,
        local_after_ms=1_010,
    )
    assert bitget.offset_ms == 5
    assert mexc.offset_ms == 505
    assert bitget.uncertainty_ms == 5
    assert bitget.to_local_time_ms(995) == 1_000
    assert mexc.to_local_time_ms(495) == 1_000


def test_pair_tracker_uses_clock_corrected_timestamps(tmp_path):
    pair = make_pair()
    raw_writer = JsonlWriter(tmp_path / "raw.jsonl")
    pair_writer = JsonlWriter(tmp_path / "paired.jsonl")
    state = CaptureState(
        pairs=(pair,),
        raw_writer=raw_writer,
        pair_writer=pair_writer,
        max_source_skew_ms=150,
        max_receive_skew_ms=150,
        max_quote_age_ms=150,
        observation_interval_ms=60_000,
        bitget_clock=ClockCalibration(
            Exchange.BITGET,
            server_time_ms=1_000,
            local_before_ms=2_000,
            local_after_ms=2_010,
        ),
        mexc_clock=ClockCalibration(
            Exchange.MEXC,
            server_time_ms=500,
            local_before_ms=2_000,
            local_after_ms=2_010,
        ),
    )
    try:
        # Raw server timestamps differ by 500ms, but the calibrated server
        # clock offsets show they represent the same event time.
        bitget_quote = LiveQuote(
            exchange=Exchange.BITGET,
            symbol="BTCUSDT",
            bid=D("101"),
            ask=D("102"),
            last=D("101.5"),
            exchange_timestamp_ms=1_000,
            received_timestamp_ms=2_020,
        )
        mexc_quote = LiveQuote(
            exchange=Exchange.MEXC,
            symbol="BTC_USDT",
            bid=D("99"),
            ask=D("100"),
            last=D("99.5"),
            exchange_timestamp_ms=500,
            received_timestamp_ms=2_030,
        )
        state.record_quote(
            quote=bitget_quote, connection_id="b-1", raw_payload={"test": "bitget"}
        )
        state.record_quote(
            quote=mexc_quote, connection_id="m-1", raw_payload={"test": "mexc"}
        )
    finally:
        raw_writer.close()
        pair_writer.close()

    rows = [json.loads(line) for line in (tmp_path / "paired.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    row = rows[0]
    assert row["raw_exchange_timestamp_skew_ms"] == 500
    assert row["clock_corrected_exchange_timestamp_skew_ms"] == 0
    assert row["bitget_quote_age_ms"] == 15
    assert row["mexc_quote_age_ms"] == 25
    assert row["data_quality_pass"] is True


def test_pair_tracker_rejects_stale_quote_even_when_receive_times_are_close(tmp_path):
    pair = make_pair()
    raw_writer = JsonlWriter(tmp_path / "raw.jsonl")
    pair_writer = JsonlWriter(tmp_path / "paired.jsonl")
    state = CaptureState(
        pairs=(pair,),
        raw_writer=raw_writer,
        pair_writer=pair_writer,
        max_source_skew_ms=1500,
        max_receive_skew_ms=1500,
        max_quote_age_ms=1500,
        observation_interval_ms=60_000,
        bitget_clock=ClockCalibration(
            Exchange.BITGET,
            server_time_ms=1_000,
            local_before_ms=1_000,
            local_after_ms=1_000,
        ),
        mexc_clock=ClockCalibration(
            Exchange.MEXC,
            server_time_ms=500,
            local_before_ms=500,
            local_after_ms=500,
        ),
    )
    try:
        state.record_quote(
            quote=LiveQuote(
                exchange=Exchange.BITGET,
                symbol="BTCUSDT",
                bid=D("101"),
                ask=D("102"),
                last=D("101.5"),
                exchange_timestamp_ms=1_000,
                received_timestamp_ms=2_600,
            ),
            connection_id="b-1",
            raw_payload={"test": "bitget"},
        )
        state.record_quote(
            quote=LiveQuote(
                exchange=Exchange.MEXC,
                symbol="BTC_USDT",
                bid=D("99"),
                ask=D("100"),
                last=D("99.5"),
                exchange_timestamp_ms=500,
                received_timestamp_ms=3_100,
            ),
            connection_id="m-1",
            raw_payload={"test": "mexc"},
        )
    finally:
        raw_writer.close()
        pair_writer.close()

    rows = [json.loads(line) for line in (tmp_path / "paired.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["data_quality_pass"] is False
    assert "bitget_quote_age_out_of_range" in rows[0]["data_quality_reasons"]
    assert "mexc_quote_age_out_of_range" in rows[0]["data_quality_reasons"]


def test_parse_mexc_aggregate_tickers_frame_with_server_timestamp():
    frame = {
        "channel": "push.tickers",
        "ts": 1700000000123,
        "data": [
            {
                "symbol": "BTC_USDT",
                "lastPrice": 100.5,
                "bid1": 100,
                "ask1": 101,
                "volume24": 1234,
            },
            {
                "symbol": "ETH_USDT",
                "lastPrice": 50.5,
                "bid1": 50,
                "ask1": 51,
                "volume24": 4321,
            },
        ],
    }
    parsed = parse_mexc_tickers_frame(
        json.dumps(frame), received_timestamp_ms=1700000000200
    )
    assert parsed.event_type == "push.tickers"
    assert len(parsed.quotes) == 2
    assert {quote.symbol for quote in parsed.quotes} == {"BTC_USDT", "ETH_USDT"}
    assert all(quote.exchange_timestamp_ms == 1700000000123 for quote in parsed.quotes)
    assert all(quote.received_timestamp_ms == 1700000000200 for quote in parsed.quotes)


def test_parse_mexc_aggregate_tickers_quarantines_incomplete_rows():
    frame = {
        "channel": "push.tickers",
        "ts": 1700000000123,
        "data": [
            {
                "symbol": "BTC_USDT",
                "lastPrice": 100.5,
                "bid1": 100,
                "ask1": 101,
            },
            {
                "symbol": "PAUSED_USDT",
                "lastPrice": 1,
                "ask1": 1.01,
            },
        ],
    }
    parsed = parse_mexc_tickers_frame(
        json.dumps(frame), received_timestamp_ms=1700000000200
    )
    assert [quote.symbol for quote in parsed.quotes] == ["BTC_USDT"]
    assert len(parsed.row_errors) == 1
    assert parsed.row_errors[0]["symbol"] == "PAUSED_USDT"
    assert "bid1" in parsed.row_errors[0]["error"]



def test_bbo_pair_observations_are_decimated_to_one_per_minute(tmp_path):
    pair = make_pair()
    timestamp = 1_700_000_000_000
    raw_writer = JsonlWriter(tmp_path / "raw.jsonl")
    pair_writer = JsonlWriter(tmp_path / "paired.jsonl")
    state = CaptureState(
        pairs=(pair,),
        raw_writer=raw_writer,
        pair_writer=pair_writer,
        max_source_skew_ms=60_000,
        max_receive_skew_ms=60_000,
        max_quote_age_ms=120_000,
        observation_interval_ms=60_000,
        bitget_clock=ClockCalibration(
            Exchange.BITGET, timestamp, timestamp, timestamp
        ),
        mexc_clock=ClockCalibration(
            Exchange.MEXC, timestamp, timestamp, timestamp
        ),
    )
    try:
        for exchange, symbol, received in (
            (Exchange.BITGET, "BTCUSDT", timestamp + 100),
            (Exchange.MEXC, "BTC_USDT", timestamp + 200),
        ):
            state.record_quote(
                quote=LiveQuote(
                    exchange=exchange,
                    symbol=symbol,
                    bid=D("100"),
                    ask=D("101"),
                    last=D("100.5"),
                    exchange_timestamp_ms=timestamp,
                    received_timestamp_ms=received,
                ),
                connection_id="initial",
                raw_payload={"sample": "initial"},
            )
        assert state.stats["paired_observations"] == 1

        state.record_quote(
            quote=LiveQuote(
                exchange=Exchange.BITGET,
                symbol="BTCUSDT",
                bid=D("101"),
                ask=D("102"),
                last=D("101.5"),
                exchange_timestamp_ms=timestamp + 10_000,
                received_timestamp_ms=timestamp + 10_100,
            ),
            connection_id="ten-seconds",
            raw_payload={"sample": "ten-seconds"},
        )
        assert state.stats["paired_observations"] == 1

        state.record_quote(
            quote=LiveQuote(
                exchange=Exchange.BITGET,
                symbol="BTCUSDT",
                bid=D("102"),
                ask=D("103"),
                last=D("102.5"),
                exchange_timestamp_ms=timestamp + 61_000,
                received_timestamp_ms=timestamp + 61_100,
            ),
            connection_id="one-minute",
            raw_payload={"sample": "one-minute"},
        )
    finally:
        raw_writer.close()
        pair_writer.close()

    rows = [
        json.loads(line)
        for line in (tmp_path / "paired.jsonl").read_text().splitlines()
    ]
    assert len(rows) == 2
    assert rows[1]["observed_at_local_ms"] - rows[0]["observed_at_local_ms"] >= 60_000



def test_parse_mexc_symbol_ticker_subscription_ack():
    frame = {
        "channel": "rs.sub.ticker",
        "data": "success",
        "ts": "1700000000000",
    }
    parsed = parse_mexc_ticker_frame(
        json.dumps(frame), received_timestamp_ms=1700000000050
    )
    assert parsed.event_type == "rs.sub.ticker"
    assert parsed.quote is None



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


def test_parse_mexc_protobuf_ticker_detail_wrapper():
    timestamp = 1_700_000_000_000
    ticker_detail = (
        _pb_bytes(1, b"BTC_USDT")
        + _pb_bytes(2, b"100.5")
        + _pb_uint(12, timestamp)
        + _pb_bytes(13, b"100")
        + _pb_bytes(14, b"101")
    )
    wrapper = (
        _pb_bytes(1, b"BTC_USDT")
        + _pb_bytes(2, b"push.ticker")
        + _pb_uint(3, timestamp)
        + _pb_bytes(2017, ticker_detail)
    )
    parsed = parse_mexc_ticker_frame(wrapper, received_timestamp_ms=timestamp + 50)
    assert parsed.event_type == "push.ticker"
    assert parsed.quote is not None
    assert parsed.quote.symbol == "BTC_USDT"
    assert parsed.quote.bid == D("100")
    assert parsed.quote.ask == D("101")
    assert parsed.quote.last == D("100.5")
    assert parsed.quote.exchange_timestamp_ms == timestamp
