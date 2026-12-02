from decimal import Decimal as D
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from exchange_convergence.adapters import (
    BitgetPublicAdapter,
    MexcPublicAdapter,
    PublicRestClient,
    parse_bitget_contracts,
    parse_bitget_depth,
    parse_bitget_tickers,
    parse_mexc_contracts,
    parse_mexc_depth,
    parse_mexc_tickers,
)
from exchange_convergence.models import Exchange, QuantityUnit
from exchange_convergence.universe import build_common_universe


def bitget_contract_payload():
    return {
        "code": "00000",
        "msg": "success",
        "data": [
            {
                "symbol": "BTCUSDT",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "makerFeeRate": "0.0002",
                "takerFeeRate": "0.0006",
                "supportMarginCoins": ["USDT"],
                "minTradeNum": "0.001",
                "priceEndStep": "1",
                "volumePlace": "3",
                "pricePlace": "0",
                "sizeMultiplier": "0.001",
                "symbolType": "perpetual",
                "minTradeUSDT": "5",
                "symbolStatus": "normal",
            },
            {
                "symbol": "BTCUSDT_OLD",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "makerFeeRate": "0.0002",
                "takerFeeRate": "0.0006",
                "supportMarginCoins": ["USDT"],
                "minTradeNum": "0.001",
                "priceEndStep": "1",
                "volumePlace": "3",
                "pricePlace": "0",
                "sizeMultiplier": "0.001",
                "symbolType": "delivery",
                "minTradeUSDT": "5",
                "symbolStatus": "off",
            },
        ],
    }


def mexc_contract_payload():
    return {
        "success": True,
        "code": 0,
        "data": [
            {
                "symbol": "BTC_USDT",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "contractSize": "0.001",
                "futureType": 1,
                "priceUnit": "0.1",
                "volUnit": "1",
                "minVol": "1",
                "makerFeeRate": "0.0002",
                "takerFeeRate": "0.0006",
                "state": 4,
                "apiAllowed": False,
            },
            {
                "symbol": "BTC_USDT_DAILY",
                "baseCoin": "BTC",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "contractSize": "0.001",
                "futureType": 2,
                "priceUnit": "0.1",
                "volUnit": "1",
                "minVol": "1",
                "makerFeeRate": "0.0002",
                "takerFeeRate": "0.0006",
                "state": 0,
                "apiAllowed": True,
            },
            {
                "symbol": "ETH_USDT",
                "baseCoin": "ETH",
                "quoteCoin": "USDT",
                "settleCoin": "USDT",
                "contractSize": "0.01",
                "futureType": 1,
                "priceUnit": "0.01",
                "volUnit": "1",
                "minVol": "1",
                "makerFeeRate": "0.0002",
                "takerFeeRate": "0.0006",
                "state": 3,
                "apiAllowed": False,
            },
        ],
    }


def test_bitget_contract_parser_preserves_usdt_perpetual_metadata():
    specs = parse_bitget_contracts(bitget_contract_payload())
    btc = specs[0]
    assert btc.exchange is Exchange.BITGET
    assert btc.is_perpetual is True
    assert btc.is_linear is True
    assert btc.quantity_unit is QuantityUnit.BASE_ASSET
    assert btc.contract_size_base == D("1")
    assert btc.min_order_qty == D("0.001")
    assert btc.qty_step == D("0.001")
    assert btc.min_notional_usdt == D("5")
    assert btc.tick_size == D("1")
    assert btc.api_trading_allowed is True
    assert specs[1].is_perpetual is False


def test_mexc_contract_parser_uses_contract_size_and_keeps_paused_listing():
    specs = parse_mexc_contracts(mexc_contract_payload())
    btc = specs[0]
    assert btc.exchange is Exchange.MEXC
    assert btc.is_perpetual is True
    assert btc.is_linear is True
    assert btc.quantity_unit is QuantityUnit.CONTRACTS
    assert btc.contract_size_base == D("0.001")
    assert btc.native_to_base_qty(D("100")) == D("0.100")
    assert btc.min_notional_usdt is None
    assert btc.status == "pause"
    assert btc.api_trading_allowed is False
    assert specs[1].is_perpetual is False
    assert specs[2].status == "offline"
    assert specs[2].api_trading_allowed is False


def test_complete_common_universe_does_not_drop_paused_contracts():
    bitget = parse_bitget_contracts(bitget_contract_payload())
    mexc = parse_mexc_contracts(mexc_contract_payload())
    result = build_common_universe(bitget, mexc)
    assert len(result.common) == 1
    assert result.common[0].base_asset == "BTC"
    assert result.common[0].bitget.status == "normal"
    assert result.common[0].mexc.status == "pause"
    # Availability/tradability is recorded separately from universe membership.
    assert result.common[0].mexc.api_trading_allowed is False


def test_bitget_ticker_parser_uses_quote_volume_and_exchange_timestamp():
    payload = {
        "code": "00000",
        "data": [
            {
                "symbol": "BTCUSDT",
                "lastPr": "100.5",
                "bidPr": "100",
                "askPr": "101",
                "bidSz": "2",
                "askSz": "3",
                "quoteVolume": "123456",
                "ts": "1700000000000",
            }
        ],
    }
    tickers = parse_bitget_tickers(payload, received_timestamp_ms=1700000000050)
    ticker = tickers["BTCUSDT"]
    assert ticker.mid == D("100.5")
    assert ticker.turnover_24h_usdt == D("123456")
    assert ticker.timestamp_ms == 1700000000000
    assert ticker.bid_qty_native == D("2")


def test_mexc_ticker_parser_uses_amount24_turnover():
    payload = {
        "success": True,
        "code": 0,
        "data": [
            {
                "symbol": "BTC_USDT",
                "lastPrice": 100.5,
                "bid1": 100,
                "ask1": 101,
                "volume24": 999999,
                "amount24": 654321,
                "timestamp": 1700000000000,
            }
        ],
    }
    tickers = parse_mexc_tickers(payload, received_timestamp_ms=1700000000050)
    ticker = tickers["BTC_USDT"]
    assert ticker.mid == D("100.5")
    assert ticker.turnover_24h_usdt == D("654321")
    assert ticker.timestamp_ms == 1700000000000


def test_mexc_depth_quantity_is_converted_from_contracts_to_base_units():
    contract = parse_mexc_contracts(mexc_contract_payload())[0]
    payload = {
        "success": True,
        "code": 0,
        "data": {
            "asks": [[101, 10, 1]],
            "bids": [[100, 20, 2]],
            "timestamp": 1700000000000,
            "version": 5,
        },
    }
    book = parse_mexc_depth(
        payload, contract=contract, received_timestamp_ms=1700000000050
    )
    assert book.asks[0].quantity_base == D("0.010")
    assert book.bids[0].quantity_base == D("0.020")
    assert book.exchange is Exchange.MEXC


def test_bitget_depth_quantity_is_already_in_base_units():
    payload = {
        "code": "00000",
        "data": {
            "asks": [["101", "10"]],
            "bids": [["100", "20"]],
            "ts": "1700000000000",
            "scale": "0.1",
        },
    }
    book = parse_bitget_depth(
        payload, symbol="BTCUSDT", received_timestamp_ms=1700000000050
    )
    assert book.asks[0].quantity_base == D("10")
    assert book.bids[0].quantity_base == D("20")
    assert book.exchange is Exchange.BITGET


def test_exchange_error_envelopes_fail_closed():
    with pytest.raises(Exception, match="Bitget API error"):
        parse_bitget_contracts({"code": "400", "msg": "error", "data": []})
    with pytest.raises(Exception, match="MEXC API error"):
        parse_mexc_contracts({"success": False, "code": 1, "data": []})


def test_mexc_contract_parser_requires_nonzero_contract_size():
    payload = mexc_contract_payload()
    payload["data"][0]["contractSize"] = "0"
    with pytest.raises(ValueError):
        parse_mexc_contracts(payload)


def test_mexc_ticker_parser_quarantines_missing_best_bid_without_aborting():
    issues: list[dict[str, str]] = []
    payload = {
        "success": True,
        "code": 0,
        "data": [
            {
                "symbol": "BTC_USDT",
                "lastPrice": 100.5,
                "bid1": 100,
                "ask1": 101,
                "amount24": 1234,
                "timestamp": 1700000000000,
            },
            {
                "symbol": "PAUSED_USDT",
                "lastPrice": 1,
                "ask1": 1.01,
                "amount24": 10,
                "timestamp": 1700000000000,
            },
        ],
    }
    tickers = parse_mexc_tickers(
        payload, received_timestamp_ms=1700000000050, issues=issues
    )
    assert set(tickers) == {"BTC_USDT"}
    assert len(issues) == 1
    assert issues[0]["symbol"] == "PAUSED_USDT"
    assert "bid1" in issues[0]["error"]
    assert "bid1" not in issues[0]["available_fields"]


def test_bitget_ticker_parser_quarantines_invalid_spread():
    issues: list[dict[str, str]] = []
    payload = {
        "code": "00000",
        "data": [
            {
                "symbol": "BTCUSDT",
                "bidPr": "100",
                "askPr": "101",
                "quoteVolume": "1000",
                "ts": "1700000000000",
            },
            {
                "symbol": "LOCKEDUSDT",
                "bidPr": "100",
                "askPr": "100",
                "quoteVolume": "1000",
                "ts": "1700000000000",
            },
        ],
    }
    tickers = parse_bitget_tickers(
        payload, received_timestamp_ms=1700000000050, issues=issues
    )
    assert set(tickers) == {"BTCUSDT"}
    assert len(issues) == 1
    assert issues[0]["symbol"] == "LOCKEDUSDT"
    assert "invalid best bid/ask" in issues[0]["error"]


class FakePublicClient:
    def __init__(self, payload):
        self.payload = payload
        self.last_path = None

    def get_json(self, path, params=None):
        self.last_path = path
        return self.payload


def test_bitget_server_time_endpoint_parser():
    client = FakePublicClient(
        {
            "code": "00000",
            "msg": "success",
            "data": {"serverTime": "1700000000123"},
        }
    )
    adapter = BitgetPublicAdapter(client=client)
    assert adapter.server_time_ms() == 1700000000123
    assert client.last_path == "/api/v2/public/time"


def test_mexc_server_time_endpoint_parser():
    client = FakePublicClient(
        {
            "success": True,
            "code": 0,
            "data": 1700000000456,
        }
    )
    adapter = MexcPublicAdapter(client=client)
    assert adapter.server_time_ms() == 1700000000456
    assert client.last_path == "/api/v1/contract/ping"


def test_mexc_contract_adapter_uses_broad_public_contract_catalog():
    client = FakePublicClient(mexc_contract_payload())
    adapter = MexcPublicAdapter(client=client)
    contracts = adapter.contracts()
    assert len(contracts) == 3
    assert client.last_path == "/api/v1/contract/detail"


def test_mexc_country_contract_adapter_keeps_regional_availability_overlay():
    client = FakePublicClient(mexc_contract_payload())
    adapter = MexcPublicAdapter(client=client)
    contracts = adapter.country_contracts()
    assert len(contracts) == 3
    assert client.last_path == "/api/v1/contract/detail/country"



def test_public_rest_client_paces_concurrent_request_starts(monkeypatch):
    starts = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return b'{"success":true}'

    def fake_urlopen(request, timeout):
        starts.append(time.monotonic())
        time.sleep(0.01)
        return Response()

    monkeypatch.setattr("exchange_convergence.adapters.urlopen", fake_urlopen)
    client = PublicRestClient(
        base_url="https://example.test",
        timeout_seconds=1,
        min_request_interval_seconds=0.04,
        max_retries=0,
    )
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: client.get_json("/ping"), range(5)))
    assert results == [{"success": True}] * 5
    starts.sort()
    assert len(starts) == 5
    assert all(
        later - earlier >= 0.035
        for earlier, later in zip(starts, starts[1:])
    )



def test_mexc_api_adapter_uses_current_host_and_api_fee_floors():
    adapter = MexcPublicAdapter()
    assert adapter.client.base_url == "https://api.mexc.com"

    client = FakePublicClient(mexc_contract_payload())
    contracts = MexcPublicAdapter(client=client).contracts()
    assert contracts[0].maker_fee_rate == D("0.0006")
    assert contracts[0].taker_fee_rate == D("0.0008")


def test_public_rest_client_retries_mexc_json_rate_limit(monkeypatch):
    payloads = [
        b'{"success":false,"code":510,"message":"Requests are too frequent"}',
        b'{"success":true,"code":0,"data":[]}',
    ]
    calls = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return self.body

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return Response(payloads.pop(0))

    monkeypatch.setattr("exchange_convergence.adapters.urlopen", fake_urlopen)
    monkeypatch.setattr("exchange_convergence.adapters.time.sleep", lambda _: None)
    client = PublicRestClient(
        base_url="https://api.mexc.com",
        timeout_seconds=1,
        min_request_interval_seconds=0,
        max_retries=1,
    )

    assert client.get_json("/api/v1/contract/detail") == {
        "success": True, "code": 0, "data": []
    }
    assert len(calls) == 2


def test_public_rest_client_does_not_retry_non_mexc_json_510(monkeypatch):
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return b'{"code":510,"message":"not a MEXC throttle"}'

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return Response()

    monkeypatch.setattr("exchange_convergence.adapters.urlopen", fake_urlopen)
    client = PublicRestClient(
        base_url="https://example.test",
        timeout_seconds=1,
        min_request_interval_seconds=0,
        max_retries=2,
    )

    assert client.get_json("/ping") == {
        "code": 510, "message": "not a MEXC throttle"
    }
    assert len(calls) == 1

