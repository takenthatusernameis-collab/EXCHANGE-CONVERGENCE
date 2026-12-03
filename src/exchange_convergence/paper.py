"""Fail-closed, append-only paper entry ledger.

Only an AuthorizedPairEntry returned by the profitability authorization
pipeline can be booked. This module never sends orders or contacts exchanges.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .capital import PAPER_LEVERAGE, PAPER_MARGIN_PER_VENUE_USDT
from .execution import BookFill, leg_gross_pnl
from .models import Exchange, OrderBook, OrderSide, PositionSide, ZERO
from .profitability import AuthorizedPairEntry, FillCostInput


@dataclass(frozen=True, slots=True)
class PaperPosition:
    position_id: str
    symbol: str
    rich_venue: str
    entry_timestamp_ms: int
    authorization: AuthorizedPairEntry | None
    rich_entry_fill: BookFill | None = None
    cheap_entry_fill: BookFill | None = None
    entry_fees_usdt: Decimal = Decimal("0")
    rich_entry_fee_usdt: Decimal = Decimal("0")
    cheap_entry_fee_usdt: Decimal = Decimal("0")
    entry_execution_delay_cost_usdt: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class PaperClosedPosition:
    position_id: str
    symbol: str
    rich_venue: str
    entry_timestamp_ms: int
    exit_timestamp_ms: int
    realized_gross_pnl_usdt: Decimal
    entry_fees_usdt: Decimal
    exit_fees_usdt: Decimal
    funding_cash_flow_usdt: Decimal
    additional_costs_usdt: Decimal
    realized_net_pnl_usdt: Decimal
    execution_delay_cost_usdt: Decimal = Decimal("0")
    bitget_realized_net_pnl_usdt: Decimal = Decimal("0")
    mexc_realized_net_pnl_usdt: Decimal = Decimal("0")
    venue_allocation_complete: bool = True


class PaperLedger:
    """Append-only ledger for authorized paired paper entries.

    The ledger is deliberately unable to accept a raw PairEntry, a scalar
    expected-PnL estimate, or an unvalidated forecast. It accepts only the
    authorization object created after freshness, full-friction and
    out-of-sample forecast checks have passed.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        initial_balance_per_venue_usdt: Decimal = PAPER_MARGIN_PER_VENUE_USDT,
        margin_per_venue_usdt: Decimal = PAPER_MARGIN_PER_VENUE_USDT,
        leverage_per_leg: Decimal = PAPER_LEVERAGE,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initial_balance_per_venue_usdt = Decimal(str(initial_balance_per_venue_usdt))
        self.margin_per_venue_usdt = Decimal(str(margin_per_venue_usdt))
        self.leverage_per_leg = Decimal(str(leverage_per_leg))
        if not self.leverage_per_leg.is_finite() or self.leverage_per_leg <= 0:
            raise ValueError("invalid_leverage_configuration")
        if (
            not self.initial_balance_per_venue_usdt.is_finite()
            or self.initial_balance_per_venue_usdt <= 0
            or not self.margin_per_venue_usdt.is_finite()
            or self.margin_per_venue_usdt <= 0
        ):
            raise ValueError("invalid_venue_balance_configuration")
        self._positions: dict[str, PaperPosition] = {}
        self._closed_positions: dict[str, PaperClosedPosition] = {}
        self._entry_ids: set[str] = set()
        self._load()

    @property
    def open_positions(self) -> tuple[PaperPosition, ...]:
        return tuple(self._positions.values())

    @property
    def closed_positions(self) -> tuple[PaperClosedPosition, ...]:
        return tuple(self._closed_positions.values())

    @property
    def venue_balances_usdt(self) -> dict[str, Decimal]:
        """Cash balances remain separate; no implicit inter-venue transfers."""
        balances = {
            "bitget": self.initial_balance_per_venue_usdt,
            "mexc": self.initial_balance_per_venue_usdt,
        }
        for closed in self._closed_positions.values():
            if not closed.venue_allocation_complete:
                raise ValueError("closed paper position lacks reconciled per-venue PnL; new entries are blocked")
            balances["bitget"] += closed.bitget_realized_net_pnl_usdt
            balances["mexc"] += closed.mexc_realized_net_pnl_usdt
        for position in self._positions.values():
            cheap_venue = "mexc" if position.rich_venue == "bitget" else "bitget"
            balances[position.rich_venue] -= position.rich_entry_fee_usdt
            balances[cheap_venue] -= position.cheap_entry_fee_usdt
        return balances

    @property
    def reserved_margin_by_venue_usdt(self) -> dict[str, Decimal]:
        reserved = {"bitget": ZERO, "mexc": ZERO}
        for position in self._positions.values():
            if position.rich_entry_fill is None or position.cheap_entry_fill is None:
                raise ValueError("open position is missing fills required for margin accounting")
            rich_margin = position.rich_entry_fill.notional_usdt / self.leverage_per_leg
            cheap_margin = position.cheap_entry_fill.notional_usdt / self.leverage_per_leg
            cheap_venue = "mexc" if position.rich_venue == "bitget" else "bitget"
            reserved[position.rich_venue] += rich_margin
            reserved[cheap_venue] += cheap_margin
        return reserved

    @property
    def available_margin_by_venue_usdt(self) -> dict[str, Decimal]:
        balances = self.venue_balances_usdt
        reserved = self.reserved_margin_by_venue_usdt
        return {
            venue: max(ZERO, balances[venue] - reserved[venue])
            for venue in ("bitget", "mexc")
        }

    def book_entry(
        self,
        *,
        position_id: str,
        symbol: str,
        entry_timestamp_ms: int,
        authorization: AuthorizedPairEntry,
    ) -> PaperPosition:
        """Persist a paper entry only when its complete authorization is valid."""
        if not position_id.strip() or not symbol.strip():
            raise ValueError("position_id and symbol are required")
        if entry_timestamp_ms <= 0:
            raise ValueError("entry_timestamp_ms must be positive")
        if not isinstance(authorization, AuthorizedPairEntry):
            raise TypeError("paper entries require an AuthorizedPairEntry")
        self._validate_authorization(authorization)
        if position_id in self._entry_ids:
            raise ValueError(f"duplicate paper position id: {position_id}")
        if self._positions:
            raise ValueError("only one underlying spread may be open at a time")
        balances = self.venue_balances_usdt
        rich_venue = authorization.pair_entry.rich_venue
        cheap_venue = "mexc" if rich_venue == "bitget" else "bitget"
        rich_margin = authorization.pair_entry.rich_fill.notional_usdt / self.leverage_per_leg
        cheap_margin = authorization.pair_entry.cheap_fill.notional_usdt / self.leverage_per_leg
        rich_fee = (
            authorization.entry_fills[0].fill.notional_usdt
            * authorization.entry_fills[0].fee_rate
        )
        cheap_fee = (
            authorization.entry_fills[1].fill.notional_usdt
            * authorization.entry_fills[1].fee_rate
        )
        if rich_margin > self.margin_per_venue_usdt or cheap_margin > self.margin_per_venue_usdt:
            raise ValueError("paper_position_exceeds_per_venue_margin_cap")
        if balances[rich_venue] < rich_margin + rich_fee:
            raise ValueError(f"insufficient_prefunded_{rich_venue}_margin_and_entry_fee")
        if balances[cheap_venue] < cheap_margin + cheap_fee:
            raise ValueError(f"insufficient_prefunded_{cheap_venue}_margin_and_entry_fee")

        event = self._entry_event(
            position_id=position_id,
            symbol=symbol,
            entry_timestamp_ms=entry_timestamp_ms,
            authorization=authorization,
        )
        self._append_event(event)

        position = PaperPosition(
            position_id=position_id,
            symbol=symbol,
            rich_venue=authorization.pair_entry.rich_venue,
            entry_timestamp_ms=entry_timestamp_ms,
            authorization=authorization,
            rich_entry_fill=authorization.pair_entry.rich_fill,
            cheap_entry_fill=authorization.pair_entry.cheap_fill,
            entry_fees_usdt=authorization.frictions.entry_fees_usdt,
            rich_entry_fee_usdt=(
                authorization.entry_fills[0].fill.notional_usdt
                * authorization.entry_fills[0].fee_rate
            ),
            cheap_entry_fee_usdt=(
                authorization.entry_fills[1].fill.notional_usdt
                * authorization.entry_fills[1].fee_rate
            ),
            entry_execution_delay_cost_usdt=authorization.frictions.execution_delay_cost_usdt,
        )
        self._positions[position_id] = position
        self._entry_ids.add(position_id)
        return position

    def book_exit(
        self,
        *,
        position_id: str,
        exit_timestamp_ms: int,
        bitget_book: OrderBook,
        mexc_book: OrderBook,
        bitget_clock_offset_ms: int,
        mexc_clock_offset_ms: int,
        rich_exit: FillCostInput,
        cheap_exit: FillCostInput,
        now_ms: int,
        funding_cash_flow_usdt: Decimal,
        additional_costs_usdt: Decimal,
        funding_cash_flow_by_venue_usdt: dict[str, Decimal],
        additional_costs_by_venue_usdt: dict[str, Decimal],
        bitget_clock_uncertainty_ms: int = 0,
        mexc_clock_uncertainty_ms: int = 0,
        max_book_age_ms: int = 15_000,
        max_pair_timestamp_skew_ms: int = 10_000,
    ) -> PaperClosedPosition:
        """Close the entire spread with fresh, synchronized, executable exit fills.

        Funding receipts are positive and funding debits are negative. Both
        funding_cash_flow_usdt and additional_costs_usdt are mandatory inputs;
        callers must reconcile them independently and pass an explicit zero
        only when the corresponding amount is verified to be zero. Fill VWAP
        already embeds the spread and depth impact, so this method does not
        deduct execution shortfall a second time.
        """
        position = self._positions.get(position_id)
        if position is None:
            if position_id in self._closed_positions:
                raise ValueError(f"paper position is already closed: {position_id}")
            raise KeyError(f"no open paper position: {position_id}")
        if position.rich_entry_fill is None or position.cheap_entry_fill is None:
            raise ValueError("paper position is missing its entry fills")
        if exit_timestamp_ms <= position.entry_timestamp_ms:
            raise ValueError("exit timestamp must be after entry timestamp")
        if now_ms <= 0 or exit_timestamp_ms > now_ms + 1_000:
            raise ValueError("exit timestamp must be valid and not materially in the future")
        if not funding_cash_flow_usdt.is_finite():
            raise ValueError("funding_cash_flow_usdt must be finite")
        if not additional_costs_usdt.is_finite() or additional_costs_usdt < ZERO:
            raise ValueError("additional_costs_usdt must be finite and non-negative")

        self._validate_execution_books(
            bitget_book=bitget_book,
            mexc_book=mexc_book,
            now_ms=now_ms,
            bitget_clock_offset_ms=bitget_clock_offset_ms,
            mexc_clock_offset_ms=mexc_clock_offset_ms,
            bitget_clock_uncertainty_ms=bitget_clock_uncertainty_ms,
            mexc_clock_uncertainty_ms=mexc_clock_uncertainty_ms,
            max_book_age_ms=max_book_age_ms,
            max_pair_timestamp_skew_ms=max_pair_timestamp_skew_ms,
        )
        rich_book, cheap_book = (
            (bitget_book, mexc_book)
            if position.rich_venue == "bitget"
            else (mexc_book, bitget_book)
        )
        self._validate_exit_fill(position.rich_entry_fill, rich_exit, rich_book, OrderSide.BUY, "rich")
        self._validate_exit_fill(position.cheap_entry_fill, cheap_exit, cheap_book, OrderSide.SELL, "cheap")

        event = self._exit_event(
            position=position,
            exit_timestamp_ms=exit_timestamp_ms,
            rich_exit=rich_exit,
            cheap_exit=cheap_exit,
            funding_cash_flow_usdt=funding_cash_flow_usdt,
            additional_costs_usdt=additional_costs_usdt,
            funding_cash_flow_by_venue_usdt=funding_cash_flow_by_venue_usdt,
            additional_costs_by_venue_usdt=additional_costs_by_venue_usdt,
        )
        closed = self._closed_from_event(position, event, verify_recorded_values=True)
        self._append_event(event)
        del self._positions[position_id]
        self._closed_positions[position_id] = closed
        return closed

    @staticmethod
    def _validate_execution_books(
        *,
        bitget_book: OrderBook,
        mexc_book: OrderBook,
        now_ms: int,
        bitget_clock_offset_ms: int,
        mexc_clock_offset_ms: int,
        bitget_clock_uncertainty_ms: int = 0,
        mexc_clock_uncertainty_ms: int = 0,
        max_book_age_ms: int = 15_000,
        max_pair_timestamp_skew_ms: int = 10_000,
    ) -> None:
        if (
            now_ms <= 0
            or max_book_age_ms < 0
            or max_pair_timestamp_skew_ms < 0
            or bitget_clock_uncertainty_ms < 0
            or mexc_clock_uncertainty_ms < 0
        ):
            raise ValueError("execution clock, calibration uncertainty and freshness limits must be valid")
        if bitget_book.exchange is not Exchange.BITGET:
            raise ValueError("bitget_book must contain a Bitget order book")
        if mexc_book.exchange is not Exchange.MEXC:
            raise ValueError("mexc_book must contain a MEXC order book")
        for label, book in (("Bitget", bitget_book), ("MEXC", mexc_book)):
            book.validate(max_age_ms=max_book_age_ms)
            receipt_age_ms = now_ms - book.received_timestamp_ms
            if receipt_age_ms > max_book_age_ms:
                raise ValueError(f"blocked: {label} book receipt is stale")
            if receipt_age_ms < -1_000:
                raise ValueError(f"blocked: {label} book receipt timestamp is in the future")
        bitget_ts = bitget_book.exchange_timestamp_ms + bitget_clock_offset_ms
        mexc_ts = mexc_book.exchange_timestamp_ms + mexc_clock_offset_ms
        conservative_skew_ms = (
            abs(bitget_ts - mexc_ts)
            + bitget_clock_uncertainty_ms
            + mexc_clock_uncertainty_ms
        )
        if conservative_skew_ms > max_pair_timestamp_skew_ms:
            raise ValueError(
                "blocked: corrected pair timestamp skew plus calibration uncertainty "
                "exceeds the configured limit"
            )

    @staticmethod
    def _validate_exit_fill(
        entry_fill: BookFill,
        exit_input: FillCostInput,
        book: OrderBook,
        required_side: OrderSide,
        label: str,
    ) -> None:
        fill = exit_input.fill
        if fill.side is not required_side or fill.side is entry_fill.side:
            raise ValueError(f"{label} exit side must reverse its entry side")
        if fill.quantity_base != entry_fill.quantity_base:
            raise ValueError(f"{label} exit quantity must exactly match its entry quantity")
        expected_top = book.best_ask if required_side is OrderSide.BUY else book.best_bid
        if fill.top_of_book_price != expected_top:
            raise ValueError(f"{label} exit fill top-of-book price does not match the supplied book")
        if exit_input.reference_mid != book.mid_price:
            raise ValueError(f"{label} exit reference mid does not match the supplied book")
        if required_side is OrderSide.BUY and fill.average_price < expected_top:
            raise ValueError(f"{label} buy VWAP cannot be better than the supplied best ask")
        if required_side is OrderSide.SELL and fill.average_price > expected_top:
            raise ValueError(f"{label} sell VWAP cannot be better than the supplied best bid")
        expected_notional = fill.quantity_base * fill.average_price
        tolerance = Decimal("0.00000001") * max(Decimal("1"), fill.notional_usdt)
        if abs(fill.notional_usdt - expected_notional) > tolerance:
            raise ValueError(f"{label} exit fill notional does not reconcile with quantity and VWAP")

    @staticmethod
    def _fill_record(fill: BookFill) -> dict[str, str]:
        return {
            "side": fill.side.value,
            "quantity_base": str(fill.quantity_base),
            "notional_usdt": str(fill.notional_usdt),
            "average_price": str(fill.average_price),
            "top_of_book_price": str(fill.top_of_book_price),
        }

    @staticmethod
    def _fill_from_record(record: dict[str, Any]) -> BookFill:
        try:
            fill = BookFill(
                side=OrderSide(str(record["side"])),
                quantity_base=Decimal(str(record["quantity_base"])),
                notional_usdt=Decimal(str(record["notional_usdt"])),
                average_price=Decimal(str(record["average_price"])),
                # Older entry records predate top_of_book_price. Its fallback
                # is retained for replay; only new exit inputs are book-checked.
                top_of_book_price=Decimal(str(record.get("top_of_book_price", record["average_price"]))),
            )
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("paper ledger contains an invalid fill record") from exc
        values = (
            fill.quantity_base,
            fill.notional_usdt,
            fill.average_price,
            fill.top_of_book_price,
        )
        if any(not value.is_finite() or value <= ZERO for value in values):
            raise ValueError("paper ledger fill values must be finite and positive")
        return fill

    @staticmethod
    def _gross_pnl(
        position: PaperPosition, rich_exit: BookFill, cheap_exit: BookFill
    ) -> Decimal:
        assert position.rich_entry_fill is not None
        assert position.cheap_entry_fill is not None
        return leg_gross_pnl(
            position_side=PositionSide.SHORT,
            quantity_base=position.rich_entry_fill.quantity_base,
            entry_price=position.rich_entry_fill.average_price,
            exit_price=rich_exit.average_price,
        ) + leg_gross_pnl(
            position_side=PositionSide.LONG,
            quantity_base=position.cheap_entry_fill.quantity_base,
            entry_price=position.cheap_entry_fill.average_price,
            exit_price=cheap_exit.average_price,
        )

    @staticmethod
    def _exit_event(
        *,
        position: PaperPosition,
        exit_timestamp_ms: int,
        rich_exit: FillCostInput,
        cheap_exit: FillCostInput,
        funding_cash_flow_usdt: Decimal,
        additional_costs_usdt: Decimal,
        funding_cash_flow_by_venue_usdt: dict[str, Decimal],
        additional_costs_by_venue_usdt: dict[str, Decimal],
    ) -> dict[str, Any]:
        venues = {"bitget", "mexc"}
        if set(funding_cash_flow_by_venue_usdt) != venues or set(additional_costs_by_venue_usdt) != venues:
            raise ValueError("exit venue-level funding and cost allocations must cover Bitget and MEXC")
        funding_by_venue = {
            venue: Decimal(str(funding_cash_flow_by_venue_usdt[venue]))
            for venue in venues
        }
        costs_by_venue = {
            venue: Decimal(str(additional_costs_by_venue_usdt[venue]))
            for venue in venues
        }
        if any(not value.is_finite() for value in funding_by_venue.values()):
            raise ValueError("venue-level funding cash flows must be finite")
        if any(not value.is_finite() or value < ZERO for value in costs_by_venue.values()):
            raise ValueError("venue-level additional costs must be finite and non-negative")
        if sum(funding_by_venue.values(), ZERO) != funding_cash_flow_usdt:
            raise ValueError("venue-level funding allocations do not reconcile")
        if sum(costs_by_venue.values(), ZERO) != additional_costs_usdt:
            raise ValueError("venue-level additional costs do not reconcile")
        exit_fees = (
            rich_exit.fill.notional_usdt * rich_exit.fee_rate
            + cheap_exit.fill.notional_usdt * cheap_exit.fee_rate
        )
        gross = PaperLedger._gross_pnl(position, rich_exit.fill, cheap_exit.fill)
        entry_delay_cost = position.entry_execution_delay_cost_usdt
        if not entry_delay_cost.is_finite() or entry_delay_cost < ZERO:
            raise ValueError("entry execution-delay cost must be finite and non-negative")
        net = (
            gross
            - position.entry_fees_usdt
            - exit_fees
            - entry_delay_cost
            - additional_costs_usdt
            + funding_cash_flow_usdt
        )
        return {
            "event": "paper_exit",
            "position_id": position.position_id,
            "timestamp_ms": exit_timestamp_ms,
            "exit_fills": {
                "rich_leg": {
                    "fill": PaperLedger._fill_record(rich_exit.fill),
                    "reference_mid": str(rich_exit.reference_mid),
                    "fee_rate": str(rich_exit.fee_rate),
                },
                "cheap_leg": {
                    "fill": PaperLedger._fill_record(cheap_exit.fill),
                    "reference_mid": str(cheap_exit.reference_mid),
                    "fee_rate": str(cheap_exit.fee_rate),
                },
            },
            "entry_execution_delay_cost_usdt": str(entry_delay_cost),
            "funding_cash_flow_usdt": str(funding_cash_flow_usdt),
            "additional_costs_usdt": str(additional_costs_usdt),
            "funding_cash_flow_by_venue_usdt": {k: str(v) for k, v in funding_by_venue.items()},
            "additional_costs_by_venue_usdt": {k: str(v) for k, v in costs_by_venue.items()},
            "realized": {
                "gross_pnl_usdt": str(gross),
                "entry_fees_usdt": str(position.entry_fees_usdt),
                "exit_fees_usdt": str(exit_fees),
                "execution_delay_cost_usdt": str(entry_delay_cost),
                "net_pnl_usdt": str(net),
            },
        }

    @staticmethod
    def _closed_from_event(
        position: PaperPosition, event: dict[str, Any], *, verify_recorded_values: bool
    ) -> PaperClosedPosition:
        try:
            exit_timestamp = int(event["timestamp_ms"])
            rich_record = event["exit_fills"]["rich_leg"]
            cheap_record = event["exit_fills"]["cheap_leg"]
            rich_exit = FillCostInput(
                fill=PaperLedger._fill_from_record(rich_record["fill"]),
                reference_mid=Decimal(str(rich_record["reference_mid"])),
                fee_rate=Decimal(str(rich_record["fee_rate"])),
            )
            cheap_exit = FillCostInput(
                fill=PaperLedger._fill_from_record(cheap_record["fill"]),
                reference_mid=Decimal(str(cheap_record["reference_mid"])),
                fee_rate=Decimal(str(cheap_record["fee_rate"])),
            )
            funding = Decimal(str(event["funding_cash_flow_usdt"]))
            additional = Decimal(str(event["additional_costs_usdt"]))
            has_entry_delay_record = "entry_execution_delay_cost_usdt" in event
            entry_delay_cost = (
                Decimal(str(event["entry_execution_delay_cost_usdt"]))
                if has_entry_delay_record else ZERO
            )
            if "funding_cash_flow_by_venue_usdt" not in event or "additional_costs_by_venue_usdt" not in event:
                raise ValueError("legacy exit event has no auditable per-venue cost allocation")
            funding_by_venue = {
                venue: Decimal(str(event["funding_cash_flow_by_venue_usdt"][venue]))
                for venue in ("bitget", "mexc")
            }
            costs_by_venue = {
                venue: Decimal(str(event["additional_costs_by_venue_usdt"][venue]))
                for venue in ("bitget", "mexc")
            }
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("paper exit event is incomplete or invalid") from exc
        if exit_timestamp <= position.entry_timestamp_ms:
            raise ValueError("paper exit timestamp must follow entry")
        if not funding.is_finite():
            raise ValueError("paper exit funding cash flow must be finite")
        if not additional.is_finite() or additional < ZERO:
            raise ValueError("paper exit additional costs must be finite and non-negative")
        if not entry_delay_cost.is_finite() or entry_delay_cost < ZERO:
            raise ValueError("paper exit execution-delay cost must be finite and non-negative")
        if has_entry_delay_record and entry_delay_cost != position.entry_execution_delay_cost_usdt:
            raise ValueError("paper exit entry execution-delay cost does not match the entry event")
        if any(not value.is_finite() for value in funding_by_venue.values()) or sum(funding_by_venue.values(), ZERO) != funding:
            raise ValueError("paper exit venue funding allocations do not reconcile")
        if any(not value.is_finite() or value < ZERO for value in costs_by_venue.values()) or sum(costs_by_venue.values(), ZERO) != additional:
            raise ValueError("paper exit venue cost allocations do not reconcile")
        assert position.rich_entry_fill is not None
        assert position.cheap_entry_fill is not None
        PaperLedger._validate_exit_sides_and_sizes(position, rich_exit.fill, cheap_exit.fill)

        gross = PaperLedger._gross_pnl(position, rich_exit.fill, cheap_exit.fill)
        exit_fees = (
            rich_exit.fill.notional_usdt * rich_exit.fee_rate
            + cheap_exit.fill.notional_usdt * cheap_exit.fee_rate
        )
        net = (
            gross - position.entry_fees_usdt - exit_fees
            - additional - entry_delay_cost + funding
        )
        rich_venue = position.rich_venue
        cheap_venue = "mexc" if rich_venue == "bitget" else "bitget"
        total_entry_notional = (
            position.rich_entry_fill.notional_usdt
            + position.cheap_entry_fill.notional_usdt
        )
        rich_delay_cost = (
            entry_delay_cost
            * position.rich_entry_fill.notional_usdt
            / total_entry_notional
        )
        cheap_delay_cost = entry_delay_cost - rich_delay_cost
        rich_gross = (
            position.rich_entry_fill.quantity_base
            * (position.rich_entry_fill.average_price - rich_exit.fill.average_price)
        )
        cheap_gross = (
            position.cheap_entry_fill.quantity_base
            * (cheap_exit.fill.average_price - position.cheap_entry_fill.average_price)
        )
        rich_exit_fee = rich_exit.fill.notional_usdt * rich_exit.fee_rate
        cheap_exit_fee = cheap_exit.fill.notional_usdt * cheap_exit.fee_rate
        venue_net = {
            rich_venue: (
                rich_gross - position.rich_entry_fee_usdt - rich_exit_fee
                - costs_by_venue[rich_venue] - rich_delay_cost
                + funding_by_venue[rich_venue]
            ),
            cheap_venue: (
                cheap_gross - position.cheap_entry_fee_usdt - cheap_exit_fee
                - costs_by_venue[cheap_venue] - cheap_delay_cost
                + funding_by_venue[cheap_venue]
            ),
        }
        if sum(venue_net.values(), ZERO) != net:
            raise ValueError("per-venue realized PnL does not reconcile to total realized PnL")
        if verify_recorded_values:
            try:
                recorded = event["realized"]
                expected = {
                    "gross_pnl_usdt": gross,
                    "entry_fees_usdt": position.entry_fees_usdt,
                    "exit_fees_usdt": exit_fees,
                    "net_pnl_usdt": net,
                }
                if "execution_delay_cost_usdt" in recorded:
                    expected["execution_delay_cost_usdt"] = entry_delay_cost
                for name, actual in expected.items():
                    if Decimal(str(recorded[name])) != actual:
                        raise ValueError(f"paper exit {name} does not reconcile")
            except (KeyError, TypeError, ArithmeticError) as exc:
                raise ValueError("paper exit realized values are incomplete or invalid") from exc
        return PaperClosedPosition(
            position_id=position.position_id,
            symbol=position.symbol,
            rich_venue=position.rich_venue,
            entry_timestamp_ms=position.entry_timestamp_ms,
            exit_timestamp_ms=exit_timestamp,
            realized_gross_pnl_usdt=gross,
            entry_fees_usdt=position.entry_fees_usdt,
            exit_fees_usdt=exit_fees,
            execution_delay_cost_usdt=entry_delay_cost,
            funding_cash_flow_usdt=funding,
            additional_costs_usdt=additional,
            realized_net_pnl_usdt=net,
            bitget_realized_net_pnl_usdt=venue_net["bitget"],
            mexc_realized_net_pnl_usdt=venue_net["mexc"],
            venue_allocation_complete=True,
        )

    @staticmethod
    def _validate_exit_sides_and_sizes(
        position: PaperPosition, rich_exit: BookFill, cheap_exit: BookFill
    ) -> None:
        assert position.rich_entry_fill is not None
        assert position.cheap_entry_fill is not None
        if rich_exit.side is not OrderSide.BUY or rich_exit.side is position.rich_entry_fill.side:
            raise ValueError("paper exit rich-leg side does not reverse entry")
        if cheap_exit.side is not OrderSide.SELL or cheap_exit.side is position.cheap_entry_fill.side:
            raise ValueError("paper exit cheap-leg side does not reverse entry")
        if rich_exit.quantity_base != position.rich_entry_fill.quantity_base:
            raise ValueError("paper exit rich-leg quantity does not match entry")
        if cheap_exit.quantity_base != position.cheap_entry_fill.quantity_base:
            raise ValueError("paper exit cheap-leg quantity does not match entry")

    def _append_event(self, event: dict[str, Any]) -> None:
        payload = (json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode()
        # O_APPEND plus one write prevents overwriting prior events. fsync
        # makes a successful return durable; a partial write fails closed on reload.
        fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            written = os.write(fd, payload)
            if written != len(payload):
                raise OSError("incomplete paper-ledger append")
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _validate_authorization(authorization: AuthorizedPairEntry) -> None:
        forecast = authorization.forecast
        frictions = authorization.frictions
        decision = authorization.decision
        if not forecast.out_of_sample_validated:
            raise ValueError("blocked: forecast is not out-of-sample validated")
        if decision.approved is not True:
            raise ValueError("blocked: profitability decision is not approved")
        if decision.expected_gross_pnl_usdt != forecast.expected_gross_pnl_usdt:
            raise ValueError("blocked: decision gross PnL does not match forecast")
        if decision.net_frictions_usdt != frictions.net_frictions_usdt:
            raise ValueError("blocked: decision frictions do not match friction ledger")
        expected_net = forecast.expected_gross_pnl_usdt - frictions.net_frictions_usdt
        if decision.expected_net_pnl_usdt != expected_net:
            raise ValueError("blocked: expected net PnL does not reconcile")
        if len(authorization.entry_fills) != 2:
            raise ValueError("blocked: per-venue entry fee inputs are missing")
        if (
            authorization.entry_fills[0].fill != authorization.pair_entry.rich_fill
            or authorization.entry_fills[1].fill != authorization.pair_entry.cheap_fill
        ):
            raise ValueError("blocked: entry fee inputs do not match authorized fills")
        entry_fee_total = sum(
            (item.fill.notional_usdt * item.fee_rate for item in authorization.entry_fills),
            ZERO,
        )
        if entry_fee_total != frictions.entry_fees_usdt:
            raise ValueError("blocked: per-venue entry fees do not reconcile")
        if expected_net <= decision.minimum_net_profit_usdt:
            raise ValueError("blocked: expected net profit does not clear minimum hurdle")

    def _entry_event(
        self,
        *,
        position_id: str,
        symbol: str,
        entry_timestamp_ms: int,
        authorization: AuthorizedPairEntry,
    ) -> dict[str, Any]:
        pair = authorization.pair_entry
        forecast = authorization.forecast
        friction = authorization.frictions
        decision = authorization.decision

        def dec(value: Decimal) -> str:
            return str(value)

        def fill_record(fill: BookFill) -> dict[str, str]:
            return {
                "side": fill.side.value,
                "quantity_base": dec(fill.quantity_base),
                "notional_usdt": dec(fill.notional_usdt),
                "average_price": dec(fill.average_price),
                "top_of_book_price": dec(fill.top_of_book_price),
            }

        cheap_venue = "mexc" if pair.rich_venue == "bitget" else "bitget"
        rich_entry_fee = (
            authorization.entry_fills[0].fill.notional_usdt
            * authorization.entry_fills[0].fee_rate
        )
        cheap_entry_fee = (
            authorization.entry_fills[1].fill.notional_usdt
            * authorization.entry_fills[1].fee_rate
        )
        return {
            "event": "paper_entry",
            "position_id": position_id,
            "symbol": symbol,
            "timestamp_ms": entry_timestamp_ms,
            "rich_venue": pair.rich_venue,
            "entry_fills": {
                "rich_leg": fill_record(pair.rich_fill),
                "cheap_leg": fill_record(pair.cheap_fill),
            },
            "entry_fees_by_venue_usdt": {
                pair.rich_venue: dec(rich_entry_fee),
                cheap_venue: dec(cheap_entry_fee),
            },
            "margin_reserved_by_venue_usdt": {
                "bitget": dec(self.margin_per_venue_usdt),
                "mexc": dec(self.margin_per_venue_usdt),
            },
            "forecast": {
                "horizon": forecast.horizon,
                "model_id": forecast.model_id,
                "holdout_id": forecast.holdout_id,
                "calibration_observation_count": forecast.calibration_observation_count,
                "validation_evidence": {
                    "report_sha256": forecast.validation_evidence.report_sha256,
                    "training_data_end_ms": forecast.validation_evidence.training_data_end_ms,
                    "holdout_start_ms": forecast.validation_evidence.holdout_start_ms,
                    "holdout_end_ms": forecast.validation_evidence.holdout_end_ms,
                    "validated_at_ms": forecast.validation_evidence.validated_at_ms,
                    "holdout_observation_count": forecast.validation_evidence.holdout_observation_count,
                    "probability_calibration_error": dec(forecast.validation_evidence.probability_calibration_error),
                    "maximum_calibration_error": dec(forecast.validation_evidence.maximum_calibration_error),
                },
                "scenarios": [
                    {
                        "name": item.name,
                        "probability": dec(item.probability),
                        "gross_pnl_usdt": dec(item.gross_pnl_usdt),
                    }
                    for item in forecast.scenarios
                ],
            },
            "frictions_usdt": {
                "entry_fees": dec(friction.entry_fees_usdt),
                "exit_fees": dec(friction.exit_fees_usdt),
                "entry_slippage": dec(friction.entry_slippage_usdt),
                "exit_slippage": dec(friction.exit_slippage_usdt),
                "execution_delay": dec(friction.execution_delay_cost_usdt),
                "gross_expenses_before_funding": dec(friction.deterministic_costs_usdt),
                "signed_funding_cash_flow": dec(friction.funding_cash_flow_usdt),
                "net_frictions_after_funding": dec(friction.net_frictions_usdt),
            },
            "profitability": {
                "expected_gross_pnl_usdt": dec(decision.expected_gross_pnl_usdt),
                "expected_net_pnl_usdt": dec(decision.expected_net_pnl_usdt),
                "minimum_net_profit_usdt": dec(decision.minimum_net_profit_usdt),
                "approved": decision.approved,
                "reason": decision.reason,
            },
        }

    def _load(self) -> None:
        self._positions = {}
        self._closed_positions = {}
        self._entry_ids = set()
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"corrupt paper ledger at line {line_number}") from exc
                if not isinstance(event, dict):
                    raise ValueError(f"invalid paper ledger record at line {line_number}")
                event_type = event.get("event")
                position_id = event.get("position_id")
                if not isinstance(position_id, str) or not position_id.strip():
                    raise ValueError(f"missing position id at line {line_number}")

                if event_type == "paper_entry":
                    if position_id in self._entry_ids:
                        raise ValueError(f"duplicate position id in ledger: {position_id}")
                    if self._positions:
                        raise ValueError("paper ledger contains overlapping open spreads")
                    try:
                        fills = event["entry_fills"]
                        rich_fill = self._fill_from_record(fills["rich_leg"])
                        cheap_fill = self._fill_from_record(fills["cheap_leg"])
                        entry_fees = Decimal(str(event["frictions_usdt"]["entry_fees"]))
                        entry_execution_delay_cost = Decimal(
                            str(event["frictions_usdt"].get("execution_delay", "0"))
                        )
                        entry_fees_by_venue = {
                            str(venue).lower(): Decimal(str(value))
                            for venue, value in event["entry_fees_by_venue_usdt"].items()
                        }
                        timestamp = int(event["timestamp_ms"])
                        symbol = str(event["symbol"])
                        rich_venue = str(event["rich_venue"]).lower()
                    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                        raise ValueError(f"invalid paper entry at line {line_number}") from exc
                    if rich_venue not in {"bitget", "mexc"}:
                        raise ValueError(f"invalid rich venue at line {line_number}")
                    if (
                        timestamp <= 0
                        or not entry_fees.is_finite()
                        or entry_fees < ZERO
                        or not entry_execution_delay_cost.is_finite()
                        or entry_execution_delay_cost < ZERO
                    ):
                        raise ValueError(f"invalid entry timestamp or fees at line {line_number}")
                    cheap_venue = "mexc" if rich_venue == "bitget" else "bitget"
                    if set(entry_fees_by_venue) != {"bitget", "mexc"}:
                        raise ValueError(f"invalid venue entry fee attribution at line {line_number}")
                    if any(not value.is_finite() or value < ZERO for value in entry_fees_by_venue.values()):
                        raise ValueError(f"invalid venue entry fee amount at line {line_number}")
                    if sum(entry_fees_by_venue.values(), ZERO) != entry_fees:
                        raise ValueError(f"venue entry fees do not reconcile at line {line_number}")
                    if rich_fill.side is not OrderSide.SELL or cheap_fill.side is not OrderSide.BUY:
                        raise ValueError(f"entry sides are invalid at line {line_number}")
                    position = PaperPosition(
                        position_id=position_id,
                        symbol=symbol,
                        rich_venue=rich_venue,
                        entry_timestamp_ms=timestamp,
                        authorization=None,
                        rich_entry_fill=rich_fill,
                        cheap_entry_fill=cheap_fill,
                        entry_fees_usdt=entry_fees,
                        rich_entry_fee_usdt=entry_fees_by_venue[rich_venue],
                        cheap_entry_fee_usdt=entry_fees_by_venue[cheap_venue],
                        entry_execution_delay_cost_usdt=entry_execution_delay_cost,
                    )
                    self._positions[position_id] = position
                    self._entry_ids.add(position_id)
                elif event_type == "paper_exit":
                    position = self._positions.get(position_id)
                    if position is None:
                        raise ValueError(f"paper exit has no open entry at line {line_number}")
                    closed = self._closed_from_event(position, event, verify_recorded_values=True)
                    del self._positions[position_id]
                    self._closed_positions[position_id] = closed
                else:
                    raise ValueError(f"unknown paper ledger event at line {line_number}")
