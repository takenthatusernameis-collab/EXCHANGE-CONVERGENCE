from decimal import Decimal as D
import json

import pytest

from exchange_convergence.models import ContractSpec, Exchange, QuantityUnit
from exchange_convergence.stream_capture import (
    CaptureState,
    JsonlWriter,
    LiveQuote,
    parse_bitget_ticker_frame,
    parse_mexc_ticker_frame,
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
