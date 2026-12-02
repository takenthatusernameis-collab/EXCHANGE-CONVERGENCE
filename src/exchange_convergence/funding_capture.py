"""Collect public historical funding observations for the shared USDT perpetual universe."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from .adapters import BitgetPublicAdapter, MexcPublicAdapter
from .universe import build_common_universe

# Keep funding REST traffic bounded; the shared MEXC client also serializes request starts.
FUNDING_CAPTURE_WORKERS = 4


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


def capture_current_funding_for_venue(
    adapter: Any,
    venue: str,
    base_asset: str,
    symbol: str,
) -> dict[str, Any]:
    """Fetch one venue's current funding quote with a per-response timestamp."""
    if venue == "bitget":
        payload = adapter.client.get_json(
            "/api/v2/mix/market/current-fund-rate",
            {"productType": "USDT-FUTURES", "symbol": symbol},
        )
        current_rows = _records(payload, venue)
        current = current_rows[0] if current_rows else {}
        reference_ms = int(current.get("nextUpdate"))
        reference_kind = "next_rate_update"
        interval = current.get("fundingRateInterval")
    elif venue == "mexc":
        payload = adapter.client.get_json(f"/api/v1/contract/funding_rate/{symbol}")
        if not isinstance(payload, dict) or payload.get("success") is False:
            raise ValueError("mexc_current_funding_error")
        current = payload.get("data") or {}
        reference_ms = int(current.get("nextSettleTime"))
        reference_kind = "next_settlement"
        interval = current.get("collectCycle")
    else:
        raise ValueError(f"unsupported funding venue: {venue}")
    rate = Decimal(str(current.get("fundingRate")))
    if not rate.is_finite() or reference_ms <= 0:
        raise ValueError("invalid_current_funding_record")
    captured = datetime.now(timezone.utc)
    return {
        "record_type": "current_estimate",
        "venue": venue,
        "base_asset": base_asset,
        "symbol": symbol,
        "funding_rate": str(rate),
        "funding_time_reference_ms": reference_ms,
        "funding_time_reference_kind": reference_kind,
        "funding_interval_hours": interval,
        "captured_at_utc": captured.isoformat(),
        "captured_at_ms": int(captured.timestamp() * 1000),
        "source": "public_current_funding_endpoint_candidate_refresh",
    }


def capture(output_dir: Path, *, state_dir: Path | None = None, limit: int = 100, workers: int = FUNDING_CAPTURE_WORKERS) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 1 <= workers <= 32:
        raise ValueError("workers must be between 1 and 32")
    output_dir.mkdir(parents=True, exist_ok=True)
    bitget, mexc = BitgetPublicAdapter(), MexcPublicAdapter()
    universe = build_common_universe(bitget.contracts(), mexc.contracts())
    captured_now = datetime.now(timezone.utc)
    captured_at = captured_now.isoformat()
    captured_at_ms = int(captured_now.timestamp() * 1000)
    output_path = output_dir / "funding_observations.jsonl"

    def capture_pair(pair: Any):
        records: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        counts = {"bitget_historical_records": 0, "mexc_historical_records": 0,
                  "bitget_current_records": 0, "mexc_current_records": 0}
        for venue, adapter, symbol in (
            ("bitget", bitget, pair.bitget.symbol),
            ("mexc", mexc, pair.mexc.symbol),
        ):
            try:
                if venue == "bitget":
                    history_payload = adapter.client.get_json(
                        "/api/v3/market/history-fund-rate",
                        {"category": "USDT-FUTURES", "symbol": symbol, "cursor": "1", "limit": str(limit)},
                    )
                else:
                    history_payload = adapter.client.get_json(
                        "/api/v1/contract/funding_rate/history",
                        {"symbol": symbol, "page_num": "1", "page_size": str(limit)},
                    )
                for item in _records(history_payload, venue):
                    rate = Decimal(str(item.get("fundingRate")))
                    stamp_raw = item.get("fundingRateTimestamp") if venue == "bitget" else item.get("settleTime")
                    stamp = int(stamp_raw)
                    if not rate.is_finite() or stamp <= 0:
                        raise ValueError("invalid_historical_funding_record")
                    records.append({
                        "venue": venue, "base_asset": pair.base_asset, "symbol": symbol,
                        "funding_rate": str(rate), "settlement_timestamp_ms": stamp,
                        "funding_interval_hours": item.get("fundingRateInterval") if venue == "bitget" else item.get("collectCycle"),
                        "captured_at_utc": captured_at, "source": "public_historical_funding_endpoint",
                    })
                    counts[f"{venue}_historical_records"] += 1
                if counts[f"{venue}_historical_records"] == 0:
                    errors.append({"venue": venue, "symbol": symbol, "error": "empty_funding_history"})
            except Exception as exc:
                errors.append({"venue": venue, "symbol": symbol, "error": f"historical:{type(exc).__name__}:{exc}"})
            try:
                if venue == "bitget":
                    payload = adapter.client.get_json(
                        "/api/v2/mix/market/current-fund-rate",
                        {"productType": "USDT-FUTURES", "symbol": symbol},
                    )
                    current_rows = _records(payload, venue)
                    current = current_rows[0] if current_rows else {}
                    reference_ms = int(current.get("nextUpdate"))
                    reference_kind = "next_rate_update"
                    interval = current.get("fundingRateInterval")
                else:
                    payload = adapter.client.get_json(f"/api/v1/contract/funding_rate/{symbol}")
                    if not isinstance(payload, dict) or payload.get("success") is False:
                        raise ValueError("mexc_current_funding_error")
                    current = payload.get("data") or {}
                    reference_ms = int(current.get("nextSettleTime"))
                    reference_kind = "next_settlement"
                    interval = current.get("collectCycle")
                rate = Decimal(str(current.get("fundingRate")))
                if not rate.is_finite() or reference_ms <= 0:
                    raise ValueError("invalid_current_funding_record")
                records.append({
                    "record_type": "current_estimate", "venue": venue,
                    "base_asset": pair.base_asset, "symbol": symbol,
                    "funding_rate": str(rate), "funding_time_reference_ms": reference_ms,
                    "funding_time_reference_kind": reference_kind,
                    "funding_interval_hours": interval, "captured_at_utc": captured_at,
                    "captured_at_ms": captured_at_ms, "source": "public_current_funding_endpoint",
                })
                counts[f"{venue}_current_records"] += 1
            except Exception as exc:
                errors.append({"venue": venue, "symbol": symbol, "error": f"current:{type(exc).__name__}:{exc}"})
        return records, counts, errors

    all_records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    counts = {"bitget_historical_records": 0, "mexc_historical_records": 0,
              "bitget_current_records": 0, "mexc_current_records": 0,
              "pairs_attempted": len(universe.common), "pairs_completed": 0}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for records, pair_counts, pair_errors in pool.map(capture_pair, universe.common):
            all_records.extend(records)
            errors.extend(pair_errors)
            for key, value in pair_counts.items():
                counts[key] += value
            counts["pairs_completed"] += 1
    all_records.sort(key=lambda row: (
        str(row.get("base_asset", "")), str(row.get("venue", "")),
        str(row.get("record_type", "historical")),
        int(row.get("settlement_timestamp_ms", row.get("captured_at_ms", 0)) or 0),
    ))
    with output_path.open("w", encoding="utf-8") as output:
        for row in all_records:
            output.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")

    complete_for_all_pairs = (
        bool(universe.common)
        and not errors
        and counts["pairs_completed"] == len(universe.common)
    )
    summary = {
        "schema_version": 2,
        "status": "complete" if complete_for_all_pairs else "partial",
        "captured_at_utc": captured_at,
        "common_universe_count": len(universe.common), "worker_count": workers,
        "counts": counts, "errors_count": len(errors), "errors_sample": errors[:100],
        "funding_observations_path": output_path.name,
        "complete_for_all_pairs": complete_for_all_pairs,
        "current_funding_records_included": True, "zero_funding_assumed": False,
        "paper_entry_authorized": False,
        "limitations": [
            "Funding records are historical observations, not certainty about future rates.",
            "Current rates are applied only when exchange timestamp semantics prove they precede the next settlement.",
            "Later forecast settlements use historical median rates and a 95th-percentile deviation reserve.",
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
                    kind = str(old.get("record_type", "historical"))
                    stamp = old.get("captured_at_ms") if kind == "current_estimate" else old.get("settlement_timestamp_ms")
                    seen.add((kind, str(old["venue"]), str(old["symbol"]), int(stamp)))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                    continue
        with target.open("a", encoding="utf-8") as handle:
            for row in all_records:
                kind = row.get("record_type", "historical")
                stamp = row.get("captured_at_ms") if kind == "current_estimate" else row.get("settlement_timestamp_ms")
                key = (kind, row["venue"], row["symbol"], int(stamp))
                if key not in seen:
                    handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
                    seen.add(key)
    return summary

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("funding-capture-output"))
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--workers", type=int, default=FUNDING_CAPTURE_WORKERS)
    args = parser.parse_args(argv)
    summary = capture(args.output_dir, state_dir=args.state_dir, limit=args.limit, workers=args.workers)
    print(json.dumps(summary, indent=2))
    # Per-symbol endpoint failures are recorded in the summary; partial
    # coverage must not stop independent execution-depth research or persistence.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
