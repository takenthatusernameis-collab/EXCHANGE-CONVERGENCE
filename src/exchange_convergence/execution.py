"""Deterministic executable-book walk and paired-leg direction logic."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .models import OrderBook, OrderSide, PositionSide, ZERO


@dataclass(frozen=True, slots=True)
class BookFill:
    side: OrderSide
    quantity_base: Decimal
    notional_usdt: Decimal
    average_price: Decimal
    top_of_book_price: Decimal

    @property
    def shortfall_usdt_vs_top(self) -> Decimal:
        if self.side is OrderSide.BUY:
            return self.notional_usdt - self.quantity_base * self.top_of_book_price
        return self.quantity_base * self.top_of_book_price - self.notional_usdt


@dataclass(frozen=True, slots=True)
class PairEntry:
    rich_venue: str
    rich_leg_side: OrderSide
    cheap_leg_side: OrderSide
    rich_fill: BookFill
    cheap_fill: BookFill

    @property
    def matched_notional_usdt(self) -> Decimal:
        return min(self.rich_fill.notional_usdt, self.cheap_fill.notional_usdt)


def walk_book_for_notional(
    book: OrderBook, *, side: OrderSide, target_notional_usdt: Decimal
) -> BookFill:
    """Walk normalized base-quantity depth to fill a quote-notional target.

    BookLevel.quantity_base must already be converted into base-asset units.
    A failure to fill the whole target raises; partial fills are never silently
    treated as complete.
    """
    if target_notional_usdt <= ZERO:
        raise ValueError("target_notional_usdt must be positive")
    levels = book.asks if side is OrderSide.BUY else book.bids
    if not levels:
        raise ValueError("insufficient depth: selected side is empty")

    remaining = target_notional_usdt
    total_qty = ZERO
    total_notional = ZERO
    for level in levels:
        level_notional = level.price * level.quantity_base
        take_notional = min(level_notional, remaining)
        take_qty = take_notional / level.price
        total_qty += take_qty
        total_notional += take_notional
        remaining -= take_notional
        if remaining <= ZERO:
            break

    if remaining > Decimal("0.000000000001"):
        raise ValueError(
            f"insufficient depth: short by {remaining} USDT for target {target_notional_usdt}"
        )
    average = total_notional / total_qty
    top = levels[0].price
    return BookFill(
        side=side,
        quantity_base=total_qty,
        notional_usdt=total_notional,
        average_price=average,
        top_of_book_price=top,
    )


def build_marketable_pair_entry(
    *,
    rich_venue: str,
    bitget_book: OrderBook,
    mexc_book: OrderBook,
    target_notional_per_leg_usdt: Decimal,
) -> PairEntry:
    """Enter short on rich venue at bids and long on cheap venue at asks."""
    rich = rich_venue.lower()
    if rich == "bitget":
        rich_book, cheap_book = bitget_book, mexc_book
    elif rich == "mexc":
        rich_book, cheap_book = mexc_book, bitget_book
    else:
        raise ValueError("rich_venue must be 'bitget' or 'mexc'")

    rich_fill = walk_book_for_notional(
        rich_book, side=OrderSide.SELL, target_notional_usdt=target_notional_per_leg_usdt
    )
    cheap_fill = walk_book_for_notional(
        cheap_book, side=OrderSide.BUY, target_notional_usdt=target_notional_per_leg_usdt
    )
    return PairEntry(
        rich_venue=rich,
        rich_leg_side=OrderSide.SELL,
        cheap_leg_side=OrderSide.BUY,
        rich_fill=rich_fill,
        cheap_fill=cheap_fill,
    )


def leg_gross_pnl(
    *,
    position_side: PositionSide,
    quantity_base: Decimal,
    entry_price: Decimal,
    exit_price: Decimal,
) -> Decimal:
    if quantity_base < ZERO or entry_price <= ZERO or exit_price <= ZERO:
        raise ValueError("quantity must be non-negative and prices must be positive")
    if position_side is PositionSide.LONG:
        return quantity_base * (exit_price - entry_price)
    return quantity_base * (entry_price - exit_price)



@dataclass(frozen=True, slots=True)
class SequentialPairExecution:
    """Paper replay of a rich-first, cheap-second paired marketable execution."""

    complete: bool
    pair_entry: PairEntry | None
    emergency_unwind_cost_usdt: Decimal
    residual_unhedged_notional_usdt: Decimal
    reason: str


def _walk_partial(
    book: OrderBook,
    *,
    side: OrderSide,
    target_notional_usdt: Decimal,
    depth_haircut: Decimal,
) -> tuple[BookFill | None, Decimal]:
    if target_notional_usdt <= ZERO or depth_haircut < ZERO or depth_haircut >= Decimal("1"):
        raise ValueError("target notional and depth haircut are invalid")
    levels = book.asks if side is OrderSide.BUY else book.bids
    remaining = target_notional_usdt
    quantity = ZERO
    notional = ZERO
    for level in levels:
        available = level.quantity_base * (Decimal("1") - depth_haircut)
        take_notional = min(available * level.price, remaining)
        take_quantity = take_notional / level.price
        quantity += take_quantity
        notional += take_notional
        remaining -= take_notional
        if remaining <= Decimal("0.000000000001"):
            break
    if quantity <= ZERO:
        return None, remaining
    top = levels[0].price
    fill = BookFill(
        side=side,
        quantity_base=quantity,
        notional_usdt=notional,
        average_price=notional / quantity,
        top_of_book_price=top,
    )
    return fill, max(ZERO, remaining)


def _unwind_fill(book: OrderBook, fill: BookFill) -> BookFill:
    side = OrderSide.BUY if fill.side is OrderSide.SELL else OrderSide.SELL
    levels = book.asks if side is OrderSide.BUY else book.bids
    remaining = fill.quantity_base
    notional = ZERO
    for level in levels:
        take = min(remaining, level.quantity_base)
        notional += take * level.price
        remaining -= take
        if remaining <= Decimal("0.000000000001"):
            break
    if remaining > Decimal("0.000000000001"):
        raise ValueError("emergency unwind depth is insufficient; residual exposure cannot be guaranteed zero")
    return BookFill(
        side=side,
        quantity_base=fill.quantity_base,
        notional_usdt=notional,
        average_price=notional / fill.quantity_base,
        top_of_book_price=levels[0].price,
    )


def simulate_sequential_pair_entry(
    *,
    rich_venue: str,
    bitget_book: OrderBook,
    mexc_book: OrderBook,
    target_notional_per_leg_usdt: Decimal,
    second_leg_depth_haircut: Decimal = Decimal("0.25"),
) -> SequentialPairExecution:
    """Replay rich-leg-first execution, stressed second-leg depth and emergency unwind.

    The first leg is never left exposed in the paper model: if either leg fails
    to reach the full target, every partial fill is immediately unwound and no
    position authorization is returned.
    """
    rich = rich_venue.lower()
    if rich == "bitget":
        rich_book, cheap_book = bitget_book, mexc_book
    elif rich == "mexc":
        rich_book, cheap_book = mexc_book, bitget_book
    else:
        raise ValueError("rich_venue must be 'bitget' or 'mexc'")

    rich_fill, rich_remaining = _walk_partial(
        rich_book,
        side=OrderSide.SELL,
        target_notional_usdt=target_notional_per_leg_usdt,
        depth_haircut=ZERO,
    )
    if rich_fill is None:
        return SequentialPairExecution(False, None, ZERO, ZERO, "rich_first_leg_unfilled")
    if rich_remaining > Decimal("0.000000000001"):
        rich_unwind = _unwind_fill(rich_book, rich_fill)
        gross = rich_fill.notional_usdt - rich_unwind.notional_usdt
        return SequentialPairExecution(
            False, None, max(ZERO, -gross), ZERO,
            "rich_first_leg_partial_filled_and_emergency_unwound",
        )

    cheap_fill, cheap_remaining = _walk_partial(
        cheap_book,
        side=OrderSide.BUY,
        target_notional_usdt=target_notional_per_leg_usdt,
        depth_haircut=second_leg_depth_haircut,
    )
    if cheap_fill is None or cheap_remaining > Decimal("0.000000000001"):
        rich_unwind = _unwind_fill(rich_book, rich_fill)
        cheap_unwind = _unwind_fill(cheap_book, cheap_fill) if cheap_fill else None
        gross = rich_fill.notional_usdt - rich_unwind.notional_usdt
        if cheap_fill and cheap_unwind:
            gross += cheap_unwind.notional_usdt - cheap_fill.notional_usdt
        return SequentialPairExecution(
            False, None, max(ZERO, -gross), ZERO,
            "cheap_second_leg_partial_filled_and_both_legs_emergency_unwound",
        )

    entry = PairEntry(
        rich_venue=rich,
        rich_leg_side=OrderSide.SELL,
        cheap_leg_side=OrderSide.BUY,
        rich_fill=rich_fill,
        cheap_fill=cheap_fill,
    )
    return SequentialPairExecution(
        True, entry, ZERO, ZERO, "both_legs_fully_filled_under_second_leg_depth_haircut"
    )
