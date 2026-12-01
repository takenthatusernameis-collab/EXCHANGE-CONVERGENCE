"""Shared quality screen for persisted cross-venue spread observations.

The raw collector has a broad recovery envelope. Research and trading inputs
must independently re-screen every persisted row so older, weaker observations
cannot contaminate forecasts, legging-risk estimates or portfolio decisions.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_BOOK_AGE_MS = 15_000
MAX_SOURCE_TIMESTAMP_SKEW_MS = 10_000
MIN_CROSS_SECTIONAL_SAMPLE = 30
CROSS_SECTIONAL_BUCKET_MS = 60_000
ROBUST_MAD_MULTIPLIER = Decimal("8")
ROBUST_NORMAL_SCALE = Decimal("1.4826")
MIN_PRICE_RATIO = Decimal("0.5")
MAX_PRICE_RATIO = Decimal("2")
SPREAD_RECONCILIATION_TOLERANCE = Decimal("0.000001")


def _positive_decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label}_invalid") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{label}_not_positive_finite")
    return result


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal("2")


def screen_research_observations(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return only observations that pass current research-grade data checks."""
    rejected: Counter[str] = Counter()
    candidates: list[dict[str, Any]] = []
    for row in rows:
        if row.get("quality_pass") is not True:
            rejected["upstream_quality_gate_failed"] += 1
            continue
        try:
            asset = str(row["base_asset"]).strip().upper()
            stamp = int(row["observed_at_ms"])
            bmid = _positive_decimal(row["bitget_mid"], "bitget_mid")
            mmid = _positive_decimal(row["mexc_mid"], "mexc_mid")
            spread = Decimal(str(row["signed_spread_100_ln"]))
            bage = int(row["bitget_book_age_ms"])
            mage = int(row["mexc_book_age_ms"])
            skew = int(row["source_timestamp_skew_ms"])
            if not asset or stamp <= 0 or not spread.is_finite():
                raise ValueError("invalid_identity_timestamp_or_spread")
            if min(bage, mage, skew) < 0:
                raise ValueError("negative_age_or_skew")
        except (KeyError, TypeError, ValueError, ArithmeticError, InvalidOperation) as exc:
            reason = str(exc) if str(exc) else "missing_or_malformed_quality_metadata"
            rejected[reason.split(":", 1)[0]] += 1
            continue

        if max(bage, mage) > MAX_BOOK_AGE_MS:
            rejected["book_age_above_research_limit"] += 1
            continue
        if skew > MAX_SOURCE_TIMESTAMP_SKEW_MS:
            rejected["cross_venue_source_skew_above_research_limit"] += 1
            continue
        ratio = bmid / mmid
        if ratio < MIN_PRICE_RATIO or ratio > MAX_PRICE_RATIO:
            rejected["contract_identity_or_price_scale_anomaly"] += 1
            continue
        expected_spread = Decimal("100") * ratio.ln()
        if abs(expected_spread - spread) > SPREAD_RECONCILIATION_TOLERANCE:
            rejected["spread_mid_reconciliation_failed"] += 1
            continue
        candidates.append({
            **row,
            "base_asset": asset,
            "observed_at_ms": stamp,
            "signed_spread_100_ln": str(spread),
            "absolute_spread": str(abs(spread)),
            "quality_screen_version": 1,
        })

    # Research observations have one intended grain: one cross-venue
    # measurement per asset and source timestamp. Collapse exact replays;
    # reject conflicting measurements rather than letting duplicates distort
    # rolling features, cross-sectional outlier cutoffs or holdout sample sizes.
    by_identity: dict[tuple[str, int], dict[str, Any]] = {}
    conflicting: set[tuple[str, int]] = set()
    duplicate_count = 0
    signature_fields = (
        "bitget_mid", "mexc_mid", "signed_spread_100_ln",
        "bitget_book_age_ms", "mexc_book_age_ms", "source_timestamp_skew_ms",
    )
    for row in candidates:
        identity = (str(row["base_asset"]), int(row["observed_at_ms"]))
        previous = by_identity.get(identity)
        if previous is None:
            by_identity[identity] = row
            continue
        if all(str(previous.get(field)) == str(row.get(field)) for field in signature_fields):
            duplicate_count += 1
        else:
            conflicting.add(identity)
    if conflicting:
        rejected["conflicting_duplicate_asset_timestamp"] += len(conflicting)
    candidates = [
        row for identity, row in by_identity.items()
        if identity not in conflicting
    ]
    if duplicate_count:
        rejected["exact_duplicate_rows_collapsed"] += duplicate_count

    by_timestamp: dict[int, list[Decimal]] = defaultdict(list)
    for row in candidates:
        by_timestamp[int(row["observed_at_ms"]) // CROSS_SECTIONAL_BUCKET_MS].append(
            abs(Decimal(str(row["signed_spread_100_ln"])))
        )
    cutoffs: dict[int, Decimal] = {}
    for stamp, values in by_timestamp.items():
        if len(values) < MIN_CROSS_SECTIONAL_SAMPLE:
            continue
        center = _median(values)
        mad = _median([abs(value - center) for value in values])
        robust = center + ROBUST_MAD_MULTIPLIER * ROBUST_NORMAL_SCALE * mad
        cutoffs[stamp] = max(robust, center * Decimal("5"))

    accepted: list[dict[str, Any]] = []
    for row in candidates:
        cutoff = cutoffs.get(int(row["observed_at_ms"]) // CROSS_SECTIONAL_BUCKET_MS)
        absolute = abs(Decimal(str(row["signed_spread_100_ln"])))
        if cutoff is not None and absolute > cutoff:
            rejected["cross_sectional_spread_outlier_review_required"] += 1
            continue
        accepted.append(row)
    return accepted, dict(sorted(rejected.items()))
