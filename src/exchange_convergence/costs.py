"""Explicit fee and funding cash-flow calculations."""

from __future__ import annotations

from decimal import Decimal

from .models import PositionSide, ZERO


def trading_fee(notional_usdt: Decimal, fee_rate: Decimal) -> Decimal:
    """Positive fee expense; do not subtract it twice from fill prices."""
    if notional_usdt < ZERO or fee_rate < ZERO:
        raise ValueError("notional and fee rate must be non-negative")
    return notional_usdt * fee_rate


def funding_cash_flow(
    *,
    position_side: PositionSide,
    position_notional_usdt: Decimal,
    funding_rate: Decimal,
) -> Decimal:
    """Cash flow at one settlement; positive means cash received.

    Under the standard perpetual funding convention, positive funding is paid
    by longs and received by shorts. Negative funding reverses the direction.
    Venue-specific sign conventions must be verified by adapter tests before
    historical values are used.
    """
    if position_notional_usdt < ZERO:
        raise ValueError("position notional must be non-negative")
    direction = Decimal("-1") if position_side is PositionSide.LONG else Decimal("1")
    return direction * position_notional_usdt * funding_rate


def net_trade_pnl(
    *,
    gross_pnl_usdt: Decimal,
    entry_fees_usdt: Decimal,
    exit_fees_usdt: Decimal,
    funding_cash_flows_usdt: Decimal,
) -> Decimal:
    """Consolidated net PnL; transfer principal is deliberately excluded."""
    if entry_fees_usdt < ZERO or exit_fees_usdt < ZERO:
        raise ValueError("fee expenses must be non-negative")
    return gross_pnl_usdt - entry_fees_usdt - exit_fees_usdt + funding_cash_flows_usdt
