"""Collect public historical funding observations for the shared USDT perpetual universe."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from .adapters import BitgetPublicAdapter, MexcPublicAdapter
from .universe import build_common_universe


def _records(payload: Any, venue: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError(f"{venue}: response must be an object")
    if venue == "bitget":
        if payload.get("code") != "00000":
            raise ValueError(f"bitget_api_error:{payload!r}")
        data = payload.get("data")
    else:
        if payload.get("success") is False or payload.get("code") not in (0, "0", None):
            raise ValueError(f"mexc_api_error:{payload!r}")
        data = payload.get("data")
    rows = data.get("resultList") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError(f"{venue}: funding history resultList missing")
    return [row for row in rows if isinstance(row, dict)]


def capture(output_dir: Path, *, state_dir: Path | None = None, limit: int = 100) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    output_dir.mkdir(parents=True, exist_ok=True)
    bitget, mexc = BitgetPublicAdapter(), MexcPublicAdapter()
    universe = build_common_universe(bitget.contracts(), mexc.contracts())
    captured_now = datetime.now(timezone.utc)
    captured_at = captured_now.isoformat()
    captured_at_ms = int(captured_now.timestamp() * 1000)
    output_path = output_dir / "funding_observations.jsonl"
    errors: list[dict[str, str]] = []
    counts = {
        "bitget_historical_records": 0,
        "mexc_historical_records": 0,
        "bitget_current_records": 0,
        "mexc_current_records": 0,
        "pairs_attempted": 0,
    }
    with output_path.open("w", encoding="utf-8") as output:
        for pair in universe.common:
            counts["pairs_attempted"] += 1
            for venue, adapter, symbol in (
                ("bitget", bitget, pair.bitget.symbol),
                ("mexc", mexc, pair.mexc.symbol),
            ):
                try:
                    if venue == "bitget":
                        payload = adapter.client.get_json(
                            "/api/v3/market/history-fund-rate",
                            {"category": "USDT-FUTURES", "symbol": symbol, "cursor": "1", "limit": str(limit)},
                        )
                    else:
                        payload = adapter.client.get_json(
                            "/api/v1/contract/funding_rate/history",
                            {"symbol": symbol, "page_num": "1", "page_size": str(limit)},
                        )
                    rows = _records(payload, venue)
                    for row in rows:
                        rate = Decimal(str(row.get("fundingRate")))
                        if not rate.is_finite():
                            raise ValueError("non_finite_funding_rate")
                        stamp_raw = row.get("fundingRateTimestamp") if venue == "bitget" else row.get("settleTime")
                        stamp = int(stamp_raw)
                        if stamp <= 0:
                            raise ValueError("invalid_funding_settlement_timestamp")
                        record = {
                            "venue": venue,
                            "base_asset": pair.base_asset,
                            "symbol": symbol,
                            "funding_rate": str(rate),
                            "settlement_timestamp_ms": stamp,
                            "funding_interval_hours": row.get("fundingRateInterval") if venue == "bitget" else row.get("collectCycle"),
                            "captured_at_utc": captured_at,
                            "source": "public_historical_funding_endpoint",
                        }
                        output.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
                        counts[f"{venue}_historical_records"] += 1
                    if not rows:
                        errors.append({"venue": venue, "symbol": symbol, "error": "empty_funding_history"})
                    try:
                        if venue == "bitget":
                            current_payload = adapter.client.get_json(
                                "/api/v2/mix/market/current-fund-rate",
                                {"productType": "USDT-FUTURES", "symbol": symbol},
                            )
                            current_rows = _records(current_payload, venue)
                            current = current_rows[0] if current_rows else {}
                            reference_timestamp = int(current.get("nextUpdate"))
                            reference_kind = "next_rate_update"
                            interval = current.get("fundingRateInterval")
                        else:
                            current_payload = adapter.client.get_json(
                                f"/api/v1/contract/funding_rate/{symbol}"
                            )
                            if not isinstance(current_payload, dict) or current_payload.get("success") is False:
                                raise ValueError(f"mexc_current_funding_error:{current_payload!r}")
                            current = current_payload.get("data") or {}
                            reference_timestamp = int(current.get("nextSettleTime"))
                            reference_kind = "next_settlement"
                            interval = current.get("collectCycle")
                        current_rate = Decimal(str(current.get("fundingRate")))
                        if not current_rate.is_finite() or reference_timestamp <= 0:
                            raise ValueError("invalid_current_funding_rate_or_settlement")
                        current_record = {
                            "record_type": "current_estimate",
                            "venue": venue,
                            "base_asset": pair.base_asset,
                            "symbol": symbol,
                            "funding_rate": str(current_rate),
                            "funding_time_reference_ms": reference_timestamp,
                            "funding_time_reference_kind": reference_kind,
                            "funding_interval_hours": interval,
                            "captured_at_utc": captured_at,
                            "captured_at_ms": captured_at_ms,
                            "source": "public_current_funding_endpoint",
                        }
                        output.write(json.dumps(current_record, sort_keys=True, separators=(",", ":")) + "\n")
                        counts[f"{venue}_current_records"] += 1
                    except Exception as exc:
                        errors.append({"venue": venue, "symbol": symbol, "error": f"current:{type(exc).__name__}:{exc}"})
                except Exception as exc:
                    errors.append({"venue": venue, "symbol": symbol, "error": f"{type(exc).__name__}:{exc}"})
    records = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    summary = {
        "schema_version": 1,
        "captured_at_utc": captured_at,
        "common_universe_count": len(universe.common),
        "counts": counts,
        "errors_count": len(errors),
        "errors_sample": errors[:100],
        "funding_observations_path": output_path.name,
        "complete_for_all_pairs": not errors and counts["pairs_attempted"] == len(universe.common),
        "current_funding_records_included": True,
        "zero_funding_assumed": False,
        "paper_entry_authorized": False,
        "limitations": [
            "Funding records are historical observations, not a forecast of future funding.",
            "Venue sign conventions and settlement timestamps must be reconciled in adapter tests before PnL booking.",
            "Missing or failed venue-symbol records remain unknown and are never imputed as zero.",
        ],
    }
    (output_dir / "funding_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if state_dir is not None:
        state_dir.mkdir(parents=True, exist_ok=True)
        target = state_dir / "funding_observations.jsonl"
        seen: set[tuple[str, str, str, int]] = set()
        if target.exists():
            for line in target.read_text(encoding="utf-8").splitlines():
                try:
                    old = json.loads(line)
                    old_type = str(old.get("record_type", "historical"))
                    old_time = (
                        old.get("captured_at_ms")
                        if old_type == "current_estimate"
                        else old.get("settlement_timestamp_ms")
                    )
                    seen.add((old_type, str(old["venue"]), str(old["symbol"]), int(old_time)))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                    continue
        with target.open("a", encoding="utf-8") as handle:
            for row in records:
                row_type = row.get("record_type", "historical")
                row_time = (
                    row.get("captured_at_ms")
                    if row_type == "current_estimate"
                    else row.get("settlement_timestamp_ms")
                )
                key = (row_type, row["venue"], row["symbol"], int(row_time))
                if key not in seen:
                    handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
                    seen.add(key)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("funding-capture-output"))
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    summary = capture(args.output_dir, state_dir=args.state_dir, limit=args.limit)
    print(json.dumps(summary, indent=2))
    return 0 if (
        summary["counts"]["bitget_historical_records"]
        and summary["counts"]["mexc_historical_records"]
        and summary["counts"]["bitget_current_records"]
        and summary["counts"]["mexc_current_records"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
