from decimal import Decimal as D

from exchange_convergence.execution import simulate_sequential_pair_entry
from exchange_convergence.models import BookLevel, Exchange, OrderBook


def _book(exchange, bids, asks):
    return OrderBook(
        exchange=exchange,
        symbol="BTCUSDT" if exchange is Exchange.BITGET else "BTC_USDT",
        exchange_timestamp_ms=1_700_000_000_000,
        received_timestamp_ms=1_700_000_000_100,
        bids=tuple(BookLevel(D(str(p)), D(str(q))) for p, q in bids),
        asks=tuple(BookLevel(D(str(p)), D(str(q))) for p, q in asks),
    )


def test_sequential_pair_replay_aborts_partial_second_leg_and_unwinds_every_fill():
    bitget = _book(Exchange.BITGET, [(101, 1)], [(102, 1)])
    mexc = _book(Exchange.MEXC, [(99, 0.1)], [(100, 0.1)])

    result = simulate_sequential_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=D("10"),
        second_leg_depth_haircut=D("0.50"),
    )

    assert result.complete is False
    assert result.pair_entry is None
    assert result.residual_unhedged_notional_usdt == 0
    assert result.emergency_unwind_cost_usdt >= 0
    assert "emergency_unwound" in result.reason


def test_sequential_pair_replay_requires_both_legs_to_survive_depth_haircut():
    bitget = _book(Exchange.BITGET, [(101, 2)], [(102, 2)])
    mexc = _book(Exchange.MEXC, [(99, 2)], [(100, 2)])

    result = simulate_sequential_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=D("10"),
        second_leg_depth_haircut=D("0.25"),
    )

    assert result.complete is True
    assert result.pair_entry is not None
    assert result.pair_entry.rich_fill.notional_usdt == D("10")
    assert result.pair_entry.cheap_fill.notional_usdt == D("10")
    assert result.residual_unhedged_notional_usdt == 0
