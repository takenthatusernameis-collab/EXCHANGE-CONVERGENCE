from decimal import Decimal as D

import pytest

from exchange_convergence.costs import funding_cash_flow, net_trade_pnl, trading_fee
from exchange_convergence.execution import (
    build_marketable_pair_entry,
    leg_gross_pnl,
    walk_book_for_notional,
)
from exchange_convergence.models import (
    BookLevel,
    ContractSpec,
    Exchange,
    OrderBook,
    OrderSide,
    PositionSide,
    QuantityUnit,
)
from exchange_convergence.signals import historical_percentile, rolling_zscore, signed_log_mid_spread_pct
from exchange_convergence.universe import build_common_universe


def make_book(exchange: Exchange, symbol: str, *, bid: str, ask: str, ts: int = 100_000) -> OrderBook:
    return OrderBook(
        exchange=exchange,
        symbol=symbol,
        exchange_timestamp_ms=ts,
        received_timestamp_ms=ts + 50,
        bids=(BookLevel(D(bid), D("10")),),
        asks=(BookLevel(D(ask), D("10")),),
    )


def make_contract(
    exchange: Exchange, symbol: str, *, base: str = "BTC", linear: bool = True
) -> ContractSpec:
    return ContractSpec(
        exchange=exchange,
        symbol=symbol,
        base_asset=base,
        quote_asset="USDT",
        settle_asset="USDT",
        is_perpetual=True,
        is_linear=linear,
        quantity_unit=QuantityUnit.BASE_ASSET if exchange is Exchange.BITGET else QuantityUnit.CONTRACTS,
        contract_size_base=D("1") if exchange is Exchange.BITGET else D("0.001"),
        min_order_qty=D("0.001"),
        qty_step=D("0.001"),
        min_notional_usdt=D("5"),
        tick_size=D("0.1"),
        maker_fee_rate=D("0.0002"),
        taker_fee_rate=D("0.0006"),
        status="normal",
    )


def test_spread_sign_is_positive_when_bitget_is_richer() -> None:
    bitget = make_book(Exchange.BITGET, "BTCUSDT", bid="101", ask="103")
    mexc = make_book(Exchange.MEXC, "BTC_USDT", bid="99", ask="101")
    assert signed_log_mid_spread_pct(bitget, mexc) > 0
    assert signed_log_mid_spread_pct(mexc, bitget) < 0


def test_entry_sells_rich_venue_and_buys_cheap_venue() -> None:
    bitget = make_book(Exchange.BITGET, "BTCUSDT", bid="101", ask="102")
    mexc = make_book(Exchange.MEXC, "BTC_USDT", bid="99", ask="100")
    entry = build_marketable_pair_entry(
        rich_venue="bitget", bitget_book=bitget, mexc_book=mexc,
        target_notional_per_leg_usdt=D("500")
    )
    assert entry.rich_leg_side is OrderSide.SELL
    assert entry.cheap_leg_side is OrderSide.BUY
    assert entry.rich_fill.average_price == D("101")
    assert entry.cheap_fill.average_price == D("100")


def test_reversed_entry_uses_mexc_as_rich_venue() -> None:
    bitget = make_book(Exchange.BITGET, "BTCUSDT", bid="99", ask="100")
    mexc = make_book(Exchange.MEXC, "BTC_USDT", bid="101", ask="102")
    entry = build_marketable_pair_entry(
        rich_venue="mexc", bitget_book=bitget, mexc_book=mexc,
        target_notional_per_leg_usdt=D("500")
    )
    assert entry.rich_venue == "mexc"
    assert entry.rich_fill.average_price == D("101")
    assert entry.cheap_fill.average_price == D("100")


def test_orderbook_walk_handles_multiple_levels() -> None:
    book = OrderBook(
        exchange=Exchange.MEXC,
        symbol="BTC_USDT",
        exchange_timestamp_ms=1000,
        received_timestamp_ms=1050,
        bids=(BookLevel(D("100"), D("1")), BookLevel(D("99"), D("2"))),
        asks=(BookLevel(D("101"), D("1")), BookLevel(D("102"), D("2"))),
    )
    fill = walk_book_for_notional(book, side=OrderSide.BUY, target_notional_usdt=D("150"))
    assert fill.notional_usdt == D("150")
    assert fill.quantity_base == D("1") + D("49") / D("102")
    assert fill.average_price > D("101")


def test_orderbook_walk_rejects_insufficient_depth() -> None:
    book = make_book(Exchange.BITGET, "BTCUSDT", bid="100", ask="101")
    with pytest.raises(ValueError, match="insufficient depth"):
        walk_book_for_notional(book, side=OrderSide.BUY, target_notional_usdt=D("2000"))


def test_orderbook_validation_rejects_stale_data() -> None:
    book = make_book(Exchange.BITGET, "BTCUSDT", bid="100", ask="101", ts=1000)
    with pytest.raises(ValueError, match="stale"):
        book.validate(max_age_ms=10)


def test_contract_matching_uses_economic_identity_not_symbol_name() -> None:
    bitget = make_contract(Exchange.BITGET, "BTCUSDT")
    mexc = make_contract(Exchange.MEXC, "BTC_USDT")
    result = build_common_universe([bitget], [mexc])
    assert len(result.common) == 1
    assert result.common[0].base_asset == "BTC"
    assert result.common[0].bitget.symbol != result.common[0].mexc.symbol


def test_contract_match_excludes_inverse_or_non_usdt_contracts() -> None:
    bitget = make_contract(Exchange.BITGET, "BTCUSDT", linear=True)
    mexc = make_contract(Exchange.MEXC, "BTC_USDT", linear=False)
    result = build_common_universe([bitget], [mexc])
    assert result.common == ()
    assert len(result.unmatched_bitget) == 1


def test_native_contract_quantity_converts_to_base_units() -> None:
    mexc = make_contract(Exchange.MEXC, "BTC_USDT")
    assert mexc.native_to_base_qty(D("100")) == D("0.100")


def test_funding_sign_is_standardized_to_position_cash_flow() -> None:
    assert funding_cash_flow(
        position_side=PositionSide.LONG,
        position_notional_usdt=D("1000"),
        funding_rate=D("0.001"),
    ) == D("-1")
    assert funding_cash_flow(
        position_side=PositionSide.SHORT,
        position_notional_usdt=D("1000"),
        funding_rate=D("0.001"),
    ) == D("1")


def test_fees_are_explicit_and_not_embedded_in_gross_pnl() -> None:
    gross = leg_gross_pnl(
        position_side=PositionSide.LONG,
        quantity_base=D("1"),
        entry_price=D("100"),
        exit_price=D("101"),
    )
    fee = trading_fee(D("100"), D("0.001"))
    assert gross == D("1")
    assert fee == D("0.100")
    assert net_trade_pnl(
        gross_pnl_usdt=gross,
        entry_fees_usdt=fee,
        exit_fees_usdt=fee,
        funding_cash_flows_usdt=D("0"),
    ) == D("0.800")


def test_rolling_zscore_and_percentile_use_prior_observations() -> None:
    assert rolling_zscore([1.0, 2.0, 3.0, 4.0, 5.0], min_observations=4) > 0
    assert historical_percentile([1.0, 2.0, 3.0, 4.0]) == 100.0
