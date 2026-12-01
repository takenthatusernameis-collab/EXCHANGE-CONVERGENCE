"""Normalize the final full-universe paired-depth screen into research features.

The capture is deliberately refreshed immediately before portfolio decisions:
a long upstream research cycle must not leave the entry signal stale when the
executable books themselves are fresh.
"""
from __future__ import annotations

import argparse
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def adapt_rows(source: Path, output: Path) -> dict[str, int]:
    accepted = 0
    rejected = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    with source.open(encoding="utf-8") as reader, temporary.open("w", encoding="utf-8") as writer:
        for line in reader:
            try:
                row = json.loads(line)
                stamp = int(row["observed_at_local_ms"])
                bitget_bid = Decimal(str(row["bitget_best_bid"]))
                bitget_ask = Decimal(str(row["bitget_best_ask"]))
                mexc_bid = Decimal(str(row["mexc_best_bid"]))
                mexc_ask = Decimal(str(row["mexc_best_ask"]))
                if min(bitget_bid, bitget_ask, mexc_bid, mexc_ask) <= 0:
                    raise ValueError("non_positive_best_quote")
                if bitget_bid > bitget_ask or mexc_bid > mexc_ask:
                    raise ValueError("crossed_best_quote")
                bitget_mid = (bitget_bid + bitget_ask) / Decimal("2")
                mexc_mid = (mexc_bid + mexc_ask) / Decimal("2")
                spread = Decimal("100") * (bitget_mid / mexc_mid).ln()
                normalized: dict[str, Any] = {
                    "source_type": "final_live_paired_depth_capture",
                    "base_asset": str(row["base_asset"]).upper(),
                    "observed_at_ms": stamp,
                    "bitget_mid": str(bitget_mid),
                    "mexc_mid": str(mexc_mid),
                    "signed_spread_100_ln": str(spread),
                    "bitget_book_age_ms": int(row["bitget_quote_age_ms"]),
                    "mexc_book_age_ms": int(row["mexc_quote_age_ms"]),
                    "source_timestamp_skew_ms": int(row["source_timestamp_skew_ms"]),
                    "quality_pass": row.get("data_quality_pass") is True,
                    "bitget_symbol": row.get("bitget_symbol"),
                    "mexc_symbol": row.get("mexc_symbol"),
                    "bitget_sequence": row.get("bitget_sequence"),
                    "mexc_version": row.get("mexc_version"),
                }
                if stamp <= 0:
                    raise ValueError("invalid_observation_timestamp")
                if min(
                    normalized["bitget_book_age_ms"],
                    normalized["mexc_book_age_ms"],
                    normalized["source_timestamp_skew_ms"],
                ) < 0:
                    raise ValueError("negative_age_or_skew")
            except (
                KeyError, TypeError, ValueError, ArithmeticError, InvalidOperation,
                json.JSONDecodeError,
            ):
                rejected += 1
                continue
            writer.write(json.dumps(normalized, sort_keys=True, separators=(",", ":")) + "\n")
            accepted += 1
    temporary.replace(output)
    return {"accepted": accepted, "rejected": rejected}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(adapt_rows(args.input, args.output), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
