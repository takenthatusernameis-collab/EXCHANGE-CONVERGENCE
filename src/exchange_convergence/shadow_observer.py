"""Live shadow diagnostics for paired Bitget–MEXC convergence observations.

This module records quality-passing spread observations and ranks them for
research. It deliberately does not forecast convergence, authorize entries,
simulate fills, or book paper positions.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not a valid decimal") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{label} must be finite and positive")
    return result


def observe(input_path: Path, output_dir: Path, *, top_k: int = 20) -> dict[str, Any]:
    """Write auditable per-minute spread observations; never create positions."""
    if top_k < 1:
        raise ValueError("top_k must be at least one")
    output_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = output_dir / "shadow_observations.jsonl"
    counts: Counter[str] = Counter()
    accepted: list[dict[str, Any]] = []

    if input_path.exists():
        with gzip.open(input_path, "rt", encoding="utf-8") as source:
            with ledger_path.open("w", encoding="utf-8") as ledger:
                for line_number, line in enumerate(source, start=1):
                    if not line.strip():
                        continue
                    counts["rows_seen"] += 1
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"invalid JSON at input line {line_number}") from exc
                    if not isinstance(row, dict):
                        counts["invalid_row"] += 1
                        continue
                    if row.get("observation_type") == "run_final_acceptance":
                        counts["final_acceptance_rows"] += 1
                        continue
                    if row.get("quality_pass") is not True:
                        counts["quality_rejected"] += 1
                        continue
                    bitget, mexc = row.get("bitget") or {}, row.get("mexc") or {}
                    try:
                        if bitget.get("valid") is not True or mexc.get("valid") is not True:
                            raise ValueError("invalid_book")
                        bmid = _decimal(bitget.get("mid"), "bitget.mid")
                        mmid = _decimal(mexc.get("mid"), "mexc.mid")
                        observed = int(row["observed_at_ms"])
                        skew = int(row["source_timestamp_skew_ms"])
                        bage = int(bitget["age_ms"])
                        mage = int(mexc["age_ms"])
                        if min(observed, bage, mage, skew) < 0:
                            raise ValueError("negative_timestamp_or_age")
                        if max(bage, mage) > 120_000 or skew > 60_000:
                            raise ValueError("screening_freshness_gate_failed")
                    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                        counts["malformed_or_stale"] += 1
                        continue
                    spread = Decimal("100") * (bmid / mmid).ln()
                    item = {
                        "event": "shadow_spread_observation",
                        "observed_at_ms": observed,
                        "base_asset": str(row.get("base_asset") or ""),
                        "bitget_symbol": str(row.get("bitget_symbol") or ""),
                        "mexc_symbol": str(row.get("mexc_symbol") or ""),
                        "bitget_mid": str(bmid),
                        "mexc_mid": str(mmid),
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
                    }
                    ledger.write(json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n")
                    accepted.append(item)
                    counts["quality_pass_observations"] += 1
    else:
        ledger_path.write_text("", encoding="utf-8")
        counts["capture_input_missing"] += 1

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
        "schema_version": 1,
        "mode": "live_shadow_observation_only",
        "input_file": input_path.name,
        "input_present": input_path.exists(),
        "counts": dict(sorted(counts.items())),
        "unique_assets_with_quality_pass": len(latest_by_asset),
        "diagnostic_ranked_candidates": ranked,
        "strategy_entries_enabled": False,
        "paper_positions_opened": 0,
        "forecast_probabilities_emitted": False,
        "execution_fills_simulated": False,
        "activation_blockers": [
            "independently validated chronological convergence forecast",
            "target-notional liquidity and venue fee calibration",
            "partial/sequential paired execution and legging-risk model",
            "independent funding ingestion and reconciliation",
            "cross-venue capital-transfer and unavailable-capital accounting",
            "initial paper capital and portfolio risk limits",
            "multi-day scheduled reliability and gap evidence",
        ],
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
