"""Validated domain models shared by ingestion, research and simulation layers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import TypeAlias


DecimalLike: TypeAlias = Decimal | str | int
ZERO = Decimal("0")


def as_decimal(value: DecimalLike, *, field_name: str) -> Decimal:
    """Convert API scalar values to Decimal without accepting NaN or infinity."""
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise ValueError(f"{field_name} must be a finite decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return result


class Exchange(str, Enum):
    BITGET = "bitget"
    MEXC = "mexc"


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class PositionSide(str, Enum):
    LONG = "long"
    SHORT = "short"


class QuantityUnit(str, Enum):
    BASE_ASSET = "base_asset"
    CONTRACTS = "contracts"


@dataclass(frozen=True, slots=True)
class ContractSpec:
    """Venue-specific contract metadata, retaining native quantity units.

    contract_size_base is the number of base-asset units represented by one
    native order quantity unit. Bitget USDT-M orders are documented in base
    currency; MEXC metadata exposes contractSize and contract-count quantities.
    """

    exchange: Exchange
    symbol: str
    base_asset: str
    quote_asset: str
    settle_asset: str
    is_perpetual: bool
    is_linear: bool
    quantity_unit: QuantityUnit
    contract_size_base: Decimal
    min_order_qty: Decimal
    qty_step: Decimal
    min_notional_usdt: Decimal | None
    tick_size: Decimal
    maker_fee_rate: Decimal
    taker_fee_rate: Decimal
    status: str
    api_trading_allowed: bool = True

    def __post_init__(self) -> None:
        if not self.symbol.strip():
            raise ValueError("symbol cannot be empty")
        for name in ("base_asset", "quote_asset", "settle_asset"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} cannot be empty")
        for name in (
            "contract_size_base",
            "min_order_qty",
            "qty_step",
            "min_notional_usdt",
            "tick_size",
            "maker_fee_rate",
            "taker_fee_rate",
        ):
            value = getattr(self, name)
            if value is None and name == "min_notional_usdt":
                continue
            if value is None or not value.is_finite() or value < ZERO:
                raise ValueError(f"{name} must be a finite non-negative decimal")
        if self.contract_size_base <= ZERO or self.qty_step <= ZERO or self.tick_size <= ZERO:
            raise ValueError("contract_size_base, qty_step and tick_size must be positive")

    @property
    def canonical_key(self) -> tuple[str, str, str, str, bool]:
        """Identity used to match the same economic instrument across venues."""
        contract_kind = "perpetual" if self.is_perpetual else "delivery"
        return (
            self.base_asset.upper(),
            self.quote_asset.upper(),
            self.settle_asset.upper(),
            contract_kind,
            self.is_linear,
        )

    def native_to_base_qty(self, native_qty: Decimal) -> Decimal:
        if native_qty < ZERO:
            raise ValueError("native quantity cannot be negative")
        return native_qty * self.contract_size_base

    def base_to_native_qty(self, base_qty: Decimal) -> Decimal:
        if base_qty < ZERO:
            raise ValueError("base quantity cannot be negative")
        return base_qty / self.contract_size_base


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    quantity_base: Decimal

    def __post_init__(self) -> None:
        if (
            not self.price.is_finite()
            or not self.quantity_base.is_finite()
            or self.price <= ZERO
            or self.quantity_base <= ZERO
        ):
            raise ValueError("order-book prices and quantities must be finite and positive")


@dataclass(frozen=True, slots=True)
class OrderBook:
    exchange: Exchange
    symbol: str
    exchange_timestamp_ms: int
    received_timestamp_ms: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]

    @property
    def best_bid(self) -> Decimal:
        if not self.bids:
            raise ValueError("order book has no bids")
        return self.bids[0].price

    @property
    def best_ask(self) -> Decimal:
        if not self.asks:
            raise ValueError("order book has no asks")
        return self.asks[0].price

    @property
    def mid_price(self) -> Decimal:
        return (self.best_bid + self.best_ask) / Decimal("2")

    def validate(self, *, max_age_ms: int, max_future_skew_ms: int = 1_000) -> None:
        """Raise ValueError when a book is stale, crossed, empty or malformed."""
        if max_age_ms < 0 or max_future_skew_ms < 0:
            raise ValueError("timestamp tolerances must be non-negative")
        if self.exchange_timestamp_ms <= 0 or self.received_timestamp_ms <= 0:
            raise ValueError("timestamps must be positive epoch milliseconds")
        age_ms = self.received_timestamp_ms - self.exchange_timestamp_ms
        if age_ms > max_age_ms:
            raise ValueError(f"stale order book: age {age_ms}ms exceeds {max_age_ms}ms")
        if age_ms < -max_future_skew_ms:
            raise ValueError("exchange timestamp is too far in the future")
        if not self.bids or not self.asks:
            raise ValueError("order book must contain both bids and asks")
        if self.best_bid >= self.best_ask:
            raise ValueError("crossed or locked order book")
        if any(a.price < b.price for a, b in zip(self.bids, self.bids[1:])):
            raise ValueError("bids must be sorted from highest to lowest")
        if any(a.price > b.price for a, b in zip(self.asks, self.asks[1:])):
            raise ValueError("asks must be sorted from lowest to highest")
