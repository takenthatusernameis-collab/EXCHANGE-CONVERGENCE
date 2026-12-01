"""Live shadow diagnostics for paired Bitget–MEXC convergence observations.

This module preserves raw evidence, applies stricter research-quality gates,
and ranks only screened observations. It never authorizes entries or books
paper positions.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# Match the conservative executable-depth diagnostic envelope.
MAX_BOOK_AGE_MS = 15_000
MAX_SOURCE_TIMESTAMP_SKEW_MS = 10_000
MIN_CROSS_SECTIONAL_SAMPLE = 30
ROBUST_MAD_MULTIPLIER = Decimal("8")
ROBUST_NORMAL_SCALE = Decimal("1.4826")
MIN_PRICE_RATIO = Decimal("0.5")
MAX_PRICE_RATIO = Decimal("2")


def _decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not a valid decimal") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return result


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal("2")


def _parse_candidate(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    bitget, mexc = row.get("bitget") or {}, row.get("mexc") or {}
    try:
        if bitget.get("valid") is not True or mexc.get("valid") is not True:
            raise ValueError("invalid_book")
        asset = str(row.get("base_asset") or "").strip().upper()
        bitget_symbol = str(row.get("bitget_symbol") or "").strip()
        mexc_symbol = str(row.get("mexc_symbol") or "").strip()
        if not asset or not bitget_symbol or not mexc_symbol:
            raise ValueError("missing_contract_identity")
        bmid = _decimal(bitget.get("mid"), "bitget.mid")
        mmid = _decimal(mexc.get("mid"), "mexc.mid")
        observed = int(row["observed_at_ms"])
        skew = int(row["source_timestamp_skew_ms"])
        bage = int(bitget["age_ms"])
        mage = int(mexc["age_ms"])
        if min(observed, bage, mage, skew) < 0:
            raise ValueError("negative_timestamp_or_age")
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        return None, f"malformed_or_invalid:{exc}"

    if max(bage, mage) > MAX_BOOK_AGE_MS:
        return None, "book_age_above_research_limit"
    if skew > MAX_SOURCE_TIMESTAMP_SKEW_MS:
        return None, "cross_venue_source_skew_above_research_limit"

    ratio = bmid / mmid
    if ratio < MIN_PRICE_RATIO or ratio > MAX_PRICE_RATIO:
        return None, "contract_identity_or_price_scale_anomaly"

    spread = Decimal("100") * ratio.ln()
    return {
        "event": "shadow_spread_observation",
        "observed_at_ms": observed,
        "base_asset": asset,
        "bitget_symbol": bitget_symbol,
        "mexc_symbol": mexc_symbol,
        "bitget_mid": str(bmid),
        "mexc_mid": str(mmid),
        "bitget_mexc_mid_ratio": str(ratio),
        "signed_spread_100_ln": str(spread),
        "absolute_spread": str(abs(spread)),
        "rich_venue": "bitget" if spread > 0 else "mexc" if spread < 0 else None,
        "source_timestamp_skew_ms": skew,
        "bitget_book_age_ms": bage,
        "mexc_book_age_ms": mage,
        "quality_pass": True,
        "forecast_available": False,
        "paper_entry_authorized": False,
        "position_opened": False,
        "reason": "observation_only_no_validated_forecast_or_execution_model",
    }, None


def _cross_sectional_outlier_cutoffs(
    candidates: list[dict[str, Any]],
) -> dict[int, Decimal]:
    """Return robust one-minute cross-sectional spread cutoffs."""
    latest: dict[tuple[int, str], dict[str, Any]] = {}
    for item in candidates:
        minute = int(item["observed_at_ms"]) // 60_000
        key = (minute, str(item["base_asset"]))
        prior = latest.get(key)
        if prior is None or int(item["observed_at_ms"]) > int(prior["observed_at_ms"]):
            latest[key] = item
    by_minute: dict[int, list[Decimal]] = defaultdict(list)
    for (minute, _asset), item in latest.items():
        by_minute[minute].append(Decimal(item["absolute_spread"]))
    cutoffs: dict[int, Decimal] = {}
    for minute, values in by_minute.items():
        if len(values) < MIN_CROSS_SECTIONAL_SAMPLE:
            continue
        center = _median(values)
        mad = _median([abs(value - center) for value in values])
        robust_cutoff = center + ROBUST_MAD_MULTIPLIER * ROBUST_NORMAL_SCALE * mad
        cutoffs[minute] = max(robust_cutoff, center * Decimal("5"))
    return cutoffs


def observe(input_path: Path, output_dir: Path, *, top_k: int = 20) -> dict[str, Any]:
    """Write screened observations and a separate, auditable rejection ledger."""
    if top_k < 1:
        raise ValueError("top_k must be at least one")
    output_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = output_dir / "shadow_observations.jsonl"
    rejection_path = output_dir / "quality_rejections.jsonl"
    counts: Counter[str] = Counter()
    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    capture_input_status = "read_ok" if input_path.exists() else "missing"
    capture_input_error: str | None = None
    if capture_input_status == "missing":
        counts["capture_input_missing"] += 1
    else:
        try:
            with gzip.open(input_path, "rt", encoding="utf-8") as source:
                for line_number, line in enumerate(source, start=1):
                    if not line.strip():
                        continue
                    counts["rows_seen"] += 1
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"invalid JSON at input line {line_number}"
                        ) from exc
                    if not isinstance(row, dict):
                        counts["invalid_row"] += 1
                        continue
                    if row.get("observation_type") == "run_final_acceptance":
                        counts["final_acceptance_rows"] += 1
                        continue
                    if row.get("quality_pass") is not True:
                        counts["upstream_quality_rejected"] += 1
                        rejected.append({
                            "line_number": line_number,
                            "base_asset": row.get("base_asset"),
                            "observed_at_ms": row.get("observed_at_ms"),
                            "reason": "upstream_quality_gate_failed",
                            "upstream_reasons": row.get("quality_failures") or [],
                        })
                        continue
                    candidate, reason = _parse_candidate(row)
                    if reason:
                        counts[reason.split(":", 1)[0]] += 1
                        rejected.append({
                            "line_number": line_number,
                            "base_asset": row.get("base_asset"),
                            "observed_at_ms": row.get("observed_at_ms"),
                            "reason": reason,
                        })
                        continue
                    assert candidate is not None
                    candidates.append(candidate)
        except (OSError, EOFError, UnicodeDecodeError, ValueError) as exc:
            # Never promote a partial/corrupt capture into research state.
            # Emit an empty ledger and a machine-readable failure reason instead.
            capture_input_status = "read_error"
            capture_input_error = f"{type(exc).__name__}: {exc}"
            counts.clear()
            counts["capture_input_error"] += 1
            candidates.clear()
            rejected.clear()
            rejected.append({
                "reason": "capture_input_read_error",
                "detail": capture_input_error,
            })

    try:
        cutoffs = _cross_sectional_outlier_cutoffs(candidates)
    except (InvalidOperation, ArithmeticError, TypeError, ValueError) as exc:
        capture_input_status = "screen_error"
        capture_input_error = f"{type(exc).__name__}: {exc}"
        counts["cross_sectional_screen_error"] += 1
        candidates.clear()
        rejected.clear()
        rejected.append({
            "reason": "cross_sectional_screen_error",
            "detail": capture_input_error,
        })
        cutoffs = {}
    accepted: list[dict[str, Any]] = []
    for item in candidates:
        cutoff = cutoffs.get(item["observed_at_ms"] // 60_000)
        if cutoff is not None and Decimal(item["absolute_spread"]) > cutoff:
            counts["cross_sectional_spread_outlier_quarantined"] += 1
            rejected.append({
                "base_asset": item["base_asset"],
                "observed_at_ms": item["observed_at_ms"],
                "absolute_spread": item["absolute_spread"],
                "robust_cross_sectional_cutoff": str(cutoff),
                "reason": "cross_sectional_spread_outlier_review_required",
            })
            continue
        item["cross_sectional_spread_cutoff"] = (
            str(cutoff) if cutoff is not None else None
        )
        accepted.append(item)
        counts["quality_pass_observations"] += 1

    with ledger_path.open("w", encoding="utf-8") as ledger:
        for item in accepted:
            ledger.write(json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n")
    with rejection_path.open("w", encoding="utf-8") as ledger:
        for item in rejected:
            ledger.write(json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n")

    # Diagnostic ranking only; never use this ranking to open a position.
    latest_by_asset: dict[str, dict[str, Any]] = {}
    for item in accepted:
        asset = item["base_asset"]
        if asset and (
            asset not in latest_by_asset
            or item["observed_at_ms"] >= latest_by_asset[asset]["observed_at_ms"]
        ):
            latest_by_asset[asset] = item
    ranked = sorted(
        latest_by_asset.values(),
        key=lambda item: Decimal(item["absolute_spread"]),
        reverse=True,
    )[:top_k]
    summary = {
        "schema_version": 2,
        "mode": "live_shadow_observation_only",
        "input_file": input_path.name,
        "input_present": input_path.exists(),
        "capture_input_status": capture_input_status,
        "capture_input_error": capture_input_error,
        "counts": dict(sorted(counts.items())),
        "unique_assets_with_quality_pass": len(latest_by_asset),
        "diagnostic_ranked_candidates": ranked,
        "quality_gate": {
            "max_book_age_ms": MAX_BOOK_AGE_MS,
            "max_source_timestamp_skew_ms": MAX_SOURCE_TIMESTAMP_SKEW_MS,
            "price_ratio_bounds_inclusive": [
                str(MIN_PRICE_RATIO), str(MAX_PRICE_RATIO)
            ],
            "cross_sectional_outlier_method": (
                "per-observation-timestamp median + 8 * 1.4826 * MAD; "
                "minimum 30 candidates; zero-MAD floor is 5x median"
            ),
            "rejected_rows_preserved": rejection_path.name,
        },
        "strategy_entries_enabled": False,
        "paper_positions_opened": 0,
        "forecast_probabilities_emitted": False,
        "execution_fills_simulated": False,
        "activation_blockers": [
            "matured non-overlapping 24h training and independent holdout evidence",
            "candidate-specific fresh-book, fee, funding-settlement, paired-fill and emergency-unwind authorization",
            "multi-day scheduled capture, state persistence and gap-recovery reliability evidence",
        ] + (
            [f"capture_input_{capture_input_status}"]
            if capture_input_status != "read_ok" else []
        ),
    }
    (output_dir / "shadow_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--top-k", type=int, default=20)
    args = parser.parse_args(argv)
    print(json.dumps(observe(args.input, args.output_dir, top_k=args.top_k), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
