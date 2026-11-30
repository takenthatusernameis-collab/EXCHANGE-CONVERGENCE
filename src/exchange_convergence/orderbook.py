"""Fail-closed, exchange-specific incremental order-book reconstruction.

This module is a deterministic state machine only. Network subscription, REST
snapshot acquisition, buffering during snapshot fetch, and live publication are
intentionally owned by the capture layer.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass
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
    def price(self) -> Decimal:
        return as_decimal(self.price_text, field_name="book price")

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
    checksum: int | None = None


class IncrementalOrderBook:
    """Independent integrity state for one venue/symbol.

    Bitget Classic v2 is protected by its raw-text CRC32 checksum. MEXC
    incremental depth is protected by strict version continuity. The two
    mechanisms are deliberately not conflated.
    """

    def __init__(
        self,
        exchange: Exchange,
        symbol: str,
        *,
        contract_size_base: Decimal = Decimal("1"),
        max_levels_per_side: int = 200,
        require_bitget_checksum: bool = True,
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
        self.require_bitget_checksum = require_bitget_checksum
        self.bids: dict[Decimal, RawLevel] = {}
        self.asks: dict[Decimal, RawLevel] = {}
        self.initialized = False
        self.valid = False
        self.invalid_reason: str | None = "awaiting_initial_snapshot"
        self.last_version: int | None = None
        self.exchange_timestamp_ms: int | None = None
        self.received_timestamp_ms: int | None = None
        self.applied_updates = 0
        self.recovery_count = 0

    def invalidate(self, reason: str) -> None:
        """Invalidate and clear state; stale levels must never be published."""
        self.bids.clear()
        self.asks.clear()
        self.initialized = False
        self.valid = False
        self.invalid_reason = reason or "unspecified_invalidation"
        self.last_version = None
        self.exchange_timestamp_ms = None
        self.received_timestamp_ms = None

    @staticmethod
    def _parse_side(rows: Iterable[Sequence[object]]) -> dict[Decimal, RawLevel]:
        result: dict[Decimal, RawLevel] = {}
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                raise BookIntegrityError("malformed_level")
            price_text, quantity_text = str(row[0]), str(row[1])
            price = as_decimal(price_text, field_name="book price")
            quantity = as_decimal(quantity_text, field_name="book quantity")
            if price <= ZERO or quantity < ZERO:
                raise BookIntegrityError("non_positive_price_or_negative_quantity")
            if price in result:
                raise BookIntegrityError("duplicate_price_level")
            if quantity > ZERO:
                result[price] = RawLevel(price_text, quantity_text)
        return result

    def _trim(self) -> None:
        self.bids = dict(
            sorted(self.bids.items(), key=lambda item: item[0], reverse=True)[
                : self.max_levels_per_side
            ]
        )
        self.asks = dict(
            sorted(self.asks.items(), key=lambda item: item[0])[
                : self.max_levels_per_side
            ]
        )

    def _validate_uncrossed(self) -> None:
        if not self.bids or not self.asks:
            raise BookIntegrityError("empty_book_side")
        if max(self.bids) >= min(self.asks):
            raise BookIntegrityError("crossed_or_locked_book")

    def bitget_checksum(self) -> int:
        """Signed CRC32 of interleaved top-25 raw bid/ask price-quantity text."""
        bids = sorted(self.bids.items(), key=lambda item: item[0], reverse=True)[:25]
        asks = sorted(self.asks.items(), key=lambda item: item[0])[:25]
        parts: list[str] = []
        for index in range(max(len(bids), len(asks))):
            if index < len(bids):
                level = bids[index][1]
                parts.extend((level.price_text, level.quantity_text))
            if index < len(asks):
                level = asks[index][1]
                parts.extend((level.price_text, level.quantity_text))
        unsigned = zlib.crc32(":".join(parts).encode("utf-8"))
        return unsigned if unsigned < 2**31 else unsigned - 2**32

    def _verify_checksum(self, checksum: int | None) -> None:
        if checksum is None:
            if self.require_bitget_checksum:
                raise BookIntegrityError("missing_bitget_checksum")
            return
        if self.bitget_checksum() != int(checksum):
            raise BookIntegrityError("bitget_checksum_mismatch")

    def apply_snapshot(
        self,
        bids: Iterable[Sequence[object]],
        asks: Iterable[Sequence[object]],
        *,
        timestamp_ms: int,
        received_timestamp_ms: int,
        version: int | None = None,
        checksum: int | None = None,
    ) -> None:
        """Replace state from a complete snapshot; never merge it with old state."""
        try:
            if timestamp_ms <= 0 or received_timestamp_ms <= 0:
                raise BookIntegrityError("invalid_snapshot_timestamp")
            if self.exchange is Exchange.MEXC and (version is None or version < 0):
                raise BookIntegrityError("missing_or_invalid_mexc_snapshot_version")
            new_bids = self._parse_side(bids)
            new_asks = self._parse_side(asks)
            self.bids, self.asks = new_bids, new_asks
            self._trim()
            self._validate_uncrossed()
            if self.exchange is Exchange.BITGET:
                self._verify_checksum(checksum)
            self.last_version = version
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

    def apply_delta(self, delta: DepthDelta) -> None:
        """Apply one incremental event or invalidate on any uncertainty."""
        if not self.initialized or not self.valid:
            raise BookIntegrityError("book_not_initialized")
        try:
            if delta.timestamp_ms <= 0 or delta.received_timestamp_ms <= 0:
                raise BookIntegrityError("invalid_delta_timestamp")
            if self.exchange is Exchange.MEXC:
                if delta.version is None or self.last_version is None:
                    raise BookIntegrityError("missing_mexc_delta_version")
                if delta.version != self.last_version + 1:
                    raise BookIntegrityError("mexc_version_gap_or_reordering")
            elif self.exchange is Exchange.BITGET and self.require_bitget_checksum:
                if delta.checksum is None:
                    raise BookIntegrityError("missing_bitget_checksum")

            self._apply_side(self.bids, delta.bids)
            self._apply_side(self.asks, delta.asks)
            self._trim()
            self._validate_uncrossed()
            if self.exchange is Exchange.BITGET:
                self._verify_checksum(delta.checksum)

            self.last_version = (
                delta.version if self.exchange is Exchange.MEXC else self.last_version
            )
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
    ) -> None:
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
                # Absolute replacement, not addition to the prior quantity.
                side[price] = RawLevel(price_text, quantity_text)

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
