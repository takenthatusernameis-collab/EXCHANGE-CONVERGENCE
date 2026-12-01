"""Fail-closed, exchange-specific incremental order-book reconstruction.

The current Bitget UTA v3 public depth protocol uses seq/pseq continuity (the
checksum field was removed in May 2026). MEXC uses strict version continuity.
This module is a deterministic state machine; network buffering, persistence,
and live publication remain responsibilities of the capture layer.
"""
from __future__ import annotations

from dataclasses import dataclass
import heapq
from decimal import Decimal
from typing import Iterable, Sequence

from .models import BookLevel, Exchange, OrderBook, ZERO, as_decimal


class BookIntegrityError(RuntimeError):
    """Raised when an incremental event cannot be safely applied."""


@dataclass(frozen=True, slots=True)
class RawLevel:
    price_text: str
    quantity_text: str

    @property
    def quantity(self) -> Decimal:
        return as_decimal(self.quantity_text, field_name="book quantity")


@dataclass(frozen=True, slots=True)
class DepthDelta:
    """One already-decoded native-unit update event."""

    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]
    timestamp_ms: int
    received_timestamp_ms: int
    version: int | None = None
    seq: int | None = None
    pseq: int | None = None
    begin_version: int | None = None


class IncrementalOrderBook:
    """Independent integrity state for one venue/symbol.

    Bitget UTA v3 books uses seq/pseq. MEXC incremental depth uses version.
    These venue-specific continuity mechanisms are deliberately not conflated.
    """

    def __init__(
        self,
        exchange: Exchange,
        symbol: str,
        *,
        contract_size_base: Decimal = Decimal("1"),
        max_levels_per_side: int = 200,
    ) -> None:
        if not symbol.strip():
            raise ValueError("symbol cannot be empty")
        if not contract_size_base.is_finite() or contract_size_base <= ZERO:
            raise ValueError("contract_size_base must be finite and positive")
        if max_levels_per_side < 1:
            raise ValueError("max_levels_per_side must be positive")
        self.exchange = exchange
        self.symbol = symbol
        self.contract_size_base = contract_size_base
        self.max_levels_per_side = max_levels_per_side
        self.bids: dict[Decimal, RawLevel] = {}
        self.asks: dict[Decimal, RawLevel] = {}
        self.best_bid_price: Decimal | None = None
        self.best_ask_price: Decimal | None = None
        self.initialized = False
        self.valid = False
        self.invalid_reason: str | None = "awaiting_initial_snapshot"
        self.last_version: int | None = None
        self.last_sequence: int | None = None
        self.snapshot_sequence: int | None = None
        self.awaiting_first_bitget_update = False
        self.exchange_timestamp_ms: int | None = None
        self.received_timestamp_ms: int | None = None
        self.applied_updates = 0
        self.recovery_count = 0

    def invalidate(self, reason: str) -> None:
        """Invalidate and clear state; stale levels must never be published."""
        self.bids.clear()
        self.asks.clear()
        self.best_bid_price = None
        self.best_ask_price = None
        self.initialized = False
        self.valid = False
        self.invalid_reason = reason or "unspecified_invalidation"
        self.last_version = None
        self.last_sequence = None
        self.snapshot_sequence = None
        self.awaiting_first_bitget_update = False
        self.exchange_timestamp_ms = None
        self.received_timestamp_ms = None

    @staticmethod
    def _parse_side(rows: Iterable[Sequence[object]]) -> dict[Decimal, RawLevel]:
        result: dict[Decimal, RawLevel] = {}
        seen: set[Decimal] = set()
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                raise BookIntegrityError("malformed_level")
            price_text, quantity_text = str(row[0]), str(row[1])
            price = as_decimal(price_text, field_name="book price")
            quantity = as_decimal(quantity_text, field_name="book quantity")
            if price <= ZERO or quantity < ZERO:
                raise BookIntegrityError("non_positive_price_or_negative_quantity")
            if price in seen:
                raise BookIntegrityError("duplicate_price_level")
            seen.add(price)
            if quantity > ZERO:
                result[price] = RawLevel(price_text, quantity_text)
        return result

    def _trim(self) -> None:
        # Most deltas replace or delete existing levels. Avoid sorting both
        # complete sides on every frame; trim only when a new level exceeds cap.
        if len(self.bids) > self.max_levels_per_side:
            prices = heapq.nlargest(self.max_levels_per_side, self.bids)
            self.bids = {price: self.bids[price] for price in prices}
        if len(self.asks) > self.max_levels_per_side:
            prices = heapq.nsmallest(self.max_levels_per_side, self.asks)
            self.asks = {price: self.asks[price] for price in prices}

    def _validate_uncrossed(self) -> None:
        if not self.bids or not self.asks:
            raise BookIntegrityError("empty_book_side")
        if self.best_bid_price is None:
            self.best_bid_price = max(self.bids)
        if self.best_ask_price is None:
            self.best_ask_price = min(self.asks)
        if self.best_bid_price >= self.best_ask_price:
            raise BookIntegrityError("crossed_or_locked_book")

    def apply_snapshot(
        self,
        bids: Iterable[Sequence[object]],
        asks: Iterable[Sequence[object]],
        *,
        timestamp_ms: int,
        received_timestamp_ms: int,
        version: int | None = None,
        seq: int | None = None,
        pseq: int | None = None,
    ) -> None:
        """Replace state from a complete snapshot; never merge it with old state."""
        try:
            if timestamp_ms <= 0 or received_timestamp_ms <= 0:
                raise BookIntegrityError("invalid_snapshot_timestamp")
            if self.exchange is Exchange.MEXC and (version is None or version < 0):
                raise BookIntegrityError("missing_or_invalid_mexc_snapshot_version")
            if self.exchange is Exchange.BITGET:
                if seq is None or pseq is None or min(seq, pseq) < 0 or seq < pseq:
                    raise BookIntegrityError("missing_or_invalid_bitget_snapshot_sequence")
            new_bids = self._parse_side(bids)
            new_asks = self._parse_side(asks)
            self.bids, self.asks = new_bids, new_asks
            self._trim()
            self.best_bid_price = max(self.bids) if self.bids else None
            self.best_ask_price = min(self.asks) if self.asks else None
            self._validate_uncrossed()
            self.last_version = version
            self.last_sequence = seq
            self.snapshot_sequence = seq if self.exchange is Exchange.BITGET else None
            self.awaiting_first_bitget_update = self.exchange is Exchange.BITGET
            self.exchange_timestamp_ms = timestamp_ms
            self.received_timestamp_ms = received_timestamp_ms
            self.initialized = True
            self.valid = True
            self.invalid_reason = None
            self.recovery_count += 1
            self.applied_updates = 0
        except (ValueError, TypeError, ArithmeticError, BookIntegrityError) as exc:
            self.invalidate(str(exc) or "invalid_snapshot")
            if isinstance(exc, BookIntegrityError):
                raise
            raise BookIntegrityError("invalid_snapshot") from exc

    def _validate_continuity(self, delta: DepthDelta) -> None:
        if self.exchange is Exchange.MEXC:
            if delta.version is None or self.last_version is None:
                raise BookIntegrityError("missing_mexc_delta_version")
            expected_version = self.last_version + 1
            if delta.begin_version is not None:
                if delta.version < delta.begin_version:
                    raise BookIntegrityError("mexc_invalid_version_range")
                # Aggregated DepthMerge frames may overlap the local version.
                # They are applicable when their range covers the next missing
                # version; a range beginning after it is a genuine gap.
                if delta.begin_version > expected_version or delta.version < expected_version:
                    raise BookIntegrityError("mexc_version_gap_or_reordering")
            elif delta.version != expected_version:
                raise BookIntegrityError("mexc_version_gap_or_reordering")
            return

        if delta.seq is None or delta.pseq is None or min(delta.seq, delta.pseq) < 0:
            raise BookIntegrityError("missing_or_invalid_bitget_sequence")
        if delta.seq <= delta.pseq:
            raise BookIntegrityError("non_increasing_bitget_sequence")
        if self.awaiting_first_bitget_update:
            # Bitget specifies that the snapshot seq must lie within the first
            # incremental update's [pseq, seq] range.
            if self.snapshot_sequence is None or not (
                delta.pseq <= self.snapshot_sequence <= delta.seq
            ):
                raise BookIntegrityError("bitget_first_update_does_not_bridge_snapshot")
            return
        if self.last_sequence is None or delta.pseq != self.last_sequence:
            raise BookIntegrityError("bitget_sequence_gap_or_reordering")

    def apply_delta(self, delta: DepthDelta) -> None:
        """Apply one incremental event or invalidate on any uncertainty."""
        if not self.initialized or not self.valid:
            raise BookIntegrityError("book_not_initialized")
        try:
            if delta.timestamp_ms <= 0 or delta.received_timestamp_ms <= 0:
                raise BookIntegrityError("invalid_delta_timestamp")
            self._validate_continuity(delta)
            self.best_bid_price = self._apply_side(
                self.bids, delta.bids, self.best_bid_price, is_bid=True
            )
            self.best_ask_price = self._apply_side(
                self.asks, delta.asks, self.best_ask_price, is_bid=False
            )
            self._trim()
            self._validate_uncrossed()

            if self.exchange is Exchange.MEXC:
                self.last_version = delta.version
            else:
                self.last_sequence = delta.seq
                self.awaiting_first_bitget_update = False
            self.exchange_timestamp_ms = delta.timestamp_ms
            self.received_timestamp_ms = delta.received_timestamp_ms
            self.applied_updates += 1
        except (ValueError, TypeError, ArithmeticError, BookIntegrityError) as exc:
            self.invalidate(str(exc) or "invalid_delta")
            if isinstance(exc, BookIntegrityError):
                raise
            raise BookIntegrityError("invalid_delta") from exc

    @staticmethod
    def _apply_side(
        side: dict[Decimal, RawLevel],
        updates: Iterable[Sequence[object]],
        best_price: Decimal | None,
        *,
        is_bid: bool,
    ) -> Decimal | None:
        seen: set[Decimal] = set()
        for row in updates:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                raise BookIntegrityError("malformed_delta_level")
            price_text, quantity_text = str(row[0]), str(row[1])
            price = as_decimal(price_text, field_name="delta price")
            quantity = as_decimal(quantity_text, field_name="delta quantity")
            if price <= ZERO or quantity < ZERO:
                raise BookIntegrityError("invalid_delta_price_or_quantity")
            if price in seen:
                raise BookIntegrityError("duplicate_price_in_delta")
            seen.add(price)
            if quantity == ZERO:
                side.pop(price, None)
            else:
                # Both exchanges publish absolute quantities, not increments.
                side[price] = RawLevel(price_text, quantity_text)
                if (
                    best_price is None
                    or (is_bid and price > best_price)
                    or (not is_bid and price < best_price)
                ):
                    best_price = price
        if best_price not in side:
            if not side:
                return None
            best_price = max(side) if is_bid else min(side)
        return best_price

    def to_order_book(self) -> OrderBook:
        """Return a normalized immutable book only while integrity is valid."""
        if (
            not self.valid
            or not self.initialized
            or self.exchange_timestamp_ms is None
            or self.received_timestamp_ms is None
        ):
            raise BookIntegrityError(self.invalid_reason or "book_not_publishable")

        def convert(side: dict[Decimal, RawLevel], reverse: bool) -> tuple[BookLevel, ...]:
            ordered = sorted(side.items(), key=lambda item: item[0], reverse=reverse)
            return tuple(
                BookLevel(
                    price=price,
                    quantity_base=level.quantity * self.contract_size_base,
                )
                for price, level in ordered
            )

        book = OrderBook(
            exchange=self.exchange,
            symbol=self.symbol,
            exchange_timestamp_ms=self.exchange_timestamp_ms,
            received_timestamp_ms=self.received_timestamp_ms,
            bids=convert(self.bids, True),
            asks=convert(self.asks, False),
        )
        try:
            book.validate(max_age_ms=2**63 - 1, max_future_skew_ms=2**63 - 1)
        except ValueError as exc:
            self.invalidate(str(exc))
            raise BookIntegrityError("book_failed_publication_validation") from exc
        return book
