"""Canonical common-universe matching and transparent eligibility decisions."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from .models import ContractSpec, OrderBook, ZERO


@dataclass(frozen=True, slots=True)
class CommonContract:
    base_asset: str
    quote_asset: str
    settle_asset: str
    bitget: ContractSpec
    mexc: ContractSpec


@dataclass(frozen=True, slots=True)
class UniverseBuild:
    common: tuple[CommonContract, ...]
    unmatched_bitget: tuple[ContractSpec, ...]
    unmatched_mexc: tuple[ContractSpec, ...]
    ambiguous_keys: tuple[tuple[str, str, str, str, bool], ...]


def build_common_universe(
    bitget_contracts: Iterable[ContractSpec], mexc_contracts: Iterable[ContractSpec]
) -> UniverseBuild:
    """Match contracts by economic identity, never by symbol string alone.

    Only USDT-margined linear perpetuals can enter this common universe.
    A duplicate canonical key is reported as ambiguous instead of silently
    selecting one listing. Unmatched listings remain visible for audit.
    """
    bitget_all = tuple(bitget_contracts)
    mexc_all = tuple(mexc_contracts)

    def qualifies(spec: ContractSpec) -> bool:
        return (
            spec.is_perpetual
            and spec.is_linear
            and spec.quote_asset.upper() == "USDT"
            and spec.settle_asset.upper() == "USDT"
        )

    bitget = [x for x in bitget_all if x.exchange.value == "bitget" and qualifies(x)]
    mexc = [x for x in mexc_all if x.exchange.value == "mexc" and qualifies(x)]

    b_groups: dict[tuple[str, str, str, str, bool], list[ContractSpec]] = {}
    m_groups: dict[tuple[str, str, str, str, bool], list[ContractSpec]] = {}
    for spec in bitget:
        b_groups.setdefault(spec.canonical_key, []).append(spec)
    for spec in mexc:
        m_groups.setdefault(spec.canonical_key, []).append(spec)

    common: list[CommonContract] = []
    ambiguous: list[tuple[str, str, str, str, bool]] = []
    for key in sorted(set(b_groups) & set(m_groups)):
        if len(b_groups[key]) != 1 or len(m_groups[key]) != 1:
            ambiguous.append(key)
            continue
        b, m = b_groups[key][0], m_groups[key][0]
        common.append(
            CommonContract(
                base_asset=key[0],
                quote_asset=key[1],
                settle_asset=key[2],
                bitget=b,
                mexc=m,
            )
        )

    used_b = {x.bitget.symbol for x in common}
    used_m = {x.mexc.symbol for x in common}
    ambiguous_set = set(ambiguous)
    unmatched_b = tuple(
        x for x in bitget
        if x.symbol not in used_b and x.canonical_key not in ambiguous_set
    )
    unmatched_m = tuple(
        x for x in mexc
        if x.symbol not in used_m and x.canonical_key not in ambiguous_set
    )
    return UniverseBuild(
        common=tuple(common),
        unmatched_bitget=unmatched_b,
        unmatched_mexc=unmatched_m,
        ambiguous_keys=tuple(ambiguous),
    )


@dataclass(frozen=True, slots=True)
class EligibilityThresholds:
    min_turnover_24h_usdt_per_venue: Decimal
    max_book_age_ms: int
    max_cross_venue_timestamp_skew_ms: int
    min_depth_notional_usdt_per_venue: Decimal


@dataclass(frozen=True, slots=True)
class EligibilityResult:
    eligible: bool
    reasons: tuple[str, ...]


def _depth_notional(book: OrderBook) -> Decimal:
    """Conservative notional available at or better than 1% from the mid."""
    mid = book.mid_price
    lower = mid * Decimal("0.99")
    upper = mid * Decimal("1.01")
    bid_depth = sum(
        (level.price * level.quantity_base for level in book.bids if level.price >= lower), ZERO
    )
    ask_depth = sum(
        (level.price * level.quantity_base for level in book.asks if level.price <= upper), ZERO
    )
    return min(bid_depth, ask_depth)


def evaluate_eligibility(
    *,
    turnover_bitget_24h_usdt: Decimal,
    turnover_mexc_24h_usdt: Decimal,
    book_bitget: OrderBook,
    book_mexc: OrderBook,
    thresholds: EligibilityThresholds,
) -> EligibilityResult:
    """Evaluate liquidity, spread-data quality and order-book-depth gates.

    This is current eligibility only. It must not be used to delete a contract
    from the complete common-universe history.
    """
    reasons: list[str] = []
    for name, book in (("Bitget", book_bitget), ("MEXC", book_mexc)):
        try:
            book.validate(max_age_ms=thresholds.max_book_age_ms)
        except ValueError as exc:
            reasons.append(f"{name} spread-data quality: {exc}")

    if turnover_bitget_24h_usdt < thresholds.min_turnover_24h_usdt_per_venue:
        reasons.append("Bitget liquidity: 24h USDT turnover below threshold")
    if turnover_mexc_24h_usdt < thresholds.min_turnover_24h_usdt_per_venue:
        reasons.append("MEXC liquidity: 24h USDT turnover below threshold")

    skew = abs(book_bitget.exchange_timestamp_ms - book_mexc.exchange_timestamp_ms)
    if skew > thresholds.max_cross_venue_timestamp_skew_ms:
        reasons.append("Spread-data quality: cross-venue timestamp skew above threshold")

    try:
        if _depth_notional(book_bitget) < thresholds.min_depth_notional_usdt_per_venue:
            reasons.append("Bitget order-book depth: insufficient executable notional")
    except ValueError:
        pass
    try:
        if _depth_notional(book_mexc) < thresholds.min_depth_notional_usdt_per_venue:
            reasons.append("MEXC order-book depth: insufficient executable notional")
    except ValueError:
        pass

    return EligibilityResult(eligible=not reasons, reasons=tuple(reasons))
