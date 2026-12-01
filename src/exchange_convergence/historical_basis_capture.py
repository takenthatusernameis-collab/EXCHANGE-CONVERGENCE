"""Backfill a durable, synchronized daily Bitget–MEXC basis history.

Uses public market-data endpoints only. Daily close observations train the
24-hour convergence model; current order-book observations remain the live
candidate features and execution authorization still requires fresh books.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .adapters import BitgetPublicAdapter, MexcPublicAdapter, PublicApiError

DAY_MS = 86_400_000
DEFAULT_LOOKBACK_DAYS = 180
BITGET_CHUNK_DAYS = 89


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _bitget_daily(
    adapter: BitgetPublicAdapter, symbol: str, start_ms: int, end_ms: int
) -> dict[int, tuple[float, float]]:
    result: dict[int, tuple[float, float]] = {}
    cursor = start_ms
    while cursor < end_ms:
        chunk_end = min(end_ms, cursor + BITGET_CHUNK_DAYS * DAY_MS)
        payload = adapter.client.get_json(
            "/api/v2/mix/market/history-candles",
            {
                "symbol": symbol,
                "productType": "USDT-FUTURES",
                "granularity": "1Dutc",
                "startTime": str(cursor),
                "endTime": str(chunk_end),
                "limit": "200",
            },
        )
        if not isinstance(payload, dict) or payload.get("code") != "00000":
            raise PublicApiError(f"Bitget daily candles failed for {symbol}: {payload!r}")
        data = payload.get("data")
        if not isinstance(data, list):
            raise PublicApiError(f"Bitget daily candles malformed for {symbol}")
        for item in data:
            try:
                stamp, close, volume = int(item[0]), float(item[4]), float(item[5])
            except (IndexError, TypeError, ValueError):
                continue
            if (
                stamp > 0 and math.isfinite(close) and close > 0
                and math.isfinite(volume) and volume > 0
            ):
                result[stamp] = (close, volume)
        cursor = chunk_end
    return result


def _mexc_daily(
    adapter: MexcPublicAdapter, symbol: str, start_ms: int, end_ms: int
) -> dict[int, tuple[float, float]]:
    payload = adapter.client.get_json(
        f"/api/v1/contract/kline/{quote(symbol, safe='')}",
        {
            "interval": "Day1",
            "start": str(start_ms // 1000),
            "end": str(end_ms // 1000),
        },
    )
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise PublicApiError(f"MEXC daily candles failed for {symbol}: {payload!r}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise PublicApiError(f"MEXC daily candles malformed for {symbol}")
    times, closes = data.get("time"), data.get("close")
    volumes = data.get("vol", data.get("volumes"))
    if (
        not isinstance(times, list) or not isinstance(closes, list)
        or not isinstance(volumes, list)
        or len(times) != len(closes) or len(times) != len(volumes)
    ):
        raise PublicApiError(f"MEXC daily candle price/volume arrays do not align for {symbol}")
    result: dict[int, tuple[float, float]] = {}
    for stamp_raw, close_raw, volume_raw in zip(times, closes, volumes, strict=True):
        try:
            stamp, close, volume = int(stamp_raw) * 1000, float(close_raw), float(volume_raw)
        except (TypeError, ValueError):
            continue
        if (
            stamp > 0 and math.isfinite(close) and close > 0
            and math.isfinite(volume) and volume > 0
        ):
            result[stamp] = (close, volume)
    return result


def capture_daily_basis(
    *,
    universe_csv: Path,
    state_dir: Path,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    now_ms: int | None = None,
    bitget_adapter: BitgetPublicAdapter | None = None,
    mexc_adapter: MexcPublicAdapter | None = None,
) -> dict[str, Any]:
    if lookback_days < 100:
        raise ValueError("lookback_days must be at least 100 for the 24-hour independent holdout design")
    now_ms = now_ms or int(time.time() * 1000)
    state_dir.mkdir(parents=True, exist_ok=True)
    data_path = state_dir / "daily_basis_observations.jsonl"
    status_path = state_dir / "daily_basis_capture_state.json"
    existing = _read_jsonl(data_path)
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    latest_by_asset: dict[str, int] = defaultdict(int)
    for row in existing:
        try:
            asset = str(row["base_asset"]).upper()
            stamp = int(row["bar_start_ms"])
            by_key[(asset, stamp)] = row
            latest_by_asset[asset] = max(latest_by_asset[asset], stamp + DAY_MS)
        except (KeyError, TypeError, ValueError):
            continue

    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        status = {}
    completed = set(status.get("full_backfill_completed_assets", []))
    previous_lookback_days = int(status.get("lookback_days", 0) or 0)
    if previous_lookback_days < lookback_days:
        completed.clear()
    completed.intersection_update(latest_by_asset)
    bitget = bitget_adapter or BitgetPublicAdapter()
    mexc = mexc_adapter or MexcPublicAdapter()

    with universe_csv.open(encoding="utf-8", newline="") as handle:
        universe = list(csv.DictReader(handle))
    failures = []
    updated_assets = 0
    fetched_pairs = 0
    matched_bars = 0
    rejected_nonpositive_volume = 0
    rejected_price_scale = 0
    current_day_start = (now_ms // DAY_MS) * DAY_MS

    for contract in universe:
        asset = str(contract.get("base_asset", "")).upper()
        bitget_symbol = str(contract.get("bitget_symbol", ""))
        mexc_symbol = str(contract.get("mexc_symbol", ""))
        if not asset or not bitget_symbol or not mexc_symbol:
            continue
        full_backfill = asset not in completed
        if not full_backfill and latest_by_asset.get(asset, 0) >= current_day_start:
            continue
        if full_backfill:
            start_ms = now_ms - lookback_days * DAY_MS
        else:
            start_ms = max(now_ms - 4 * DAY_MS, latest_by_asset.get(asset, 0) - 2 * DAY_MS)
        try:
            bitget_rows = _bitget_daily(bitget, bitget_symbol, start_ms, now_ms)
            mexc_rows = _mexc_daily(mexc, mexc_symbol, start_ms, now_ms)
            fetched_pairs += 1
            added = 0
            for stamp in sorted(set(bitget_rows).intersection(mexc_rows)):
                if stamp % DAY_MS != 0 or stamp + DAY_MS > now_ms:
                    continue
                key = (asset, stamp)
                if key in by_key:
                    continue
                b_close, b_volume = bitget_rows[stamp]
                m_close, m_volume = mexc_rows[stamp]
                if b_volume <= 0 or m_volume <= 0:
                    rejected_nonpositive_volume += 1
                    continue
                price_ratio = b_close / m_close
                if not 0.5 <= price_ratio <= 2.0:
                    rejected_price_scale += 1
                    continue
                signed_spread = 100.0 * math.log(price_ratio)
                if not math.isfinite(signed_spread):
                    continue
                by_key[key] = {
                    "source_type": "historical_daily_candle_close",
                    "base_asset": asset,
                    "bitget_symbol": bitget_symbol,
                    "mexc_symbol": mexc_symbol,
                    "bar_start_ms": stamp,
                    "observed_at_ms": stamp + DAY_MS,
                    "bitget_mid": format(b_close, ".16g"),
                    "mexc_mid": format(m_close, ".16g"),
                    "bitget_daily_volume": format(b_volume, ".16g"),
                    "mexc_daily_volume": format(m_volume, ".16g"),
                    "price_ratio": format(price_ratio, ".16g"),
                    "signed_spread_100_ln": format(signed_spread, ".16g"),
                    "quality_pass": True,
                    "quality_basis": "matched_completed_utc_daily_closes_with_positive_volume_and_price_scale_check",
                }
                added += 1
            matched_bars += added
            if full_backfill and set(bitget_rows).intersection(mexc_rows):
                completed.add(asset)
            if added:
                updated_assets += 1
        except (PublicApiError, OSError, ValueError, TypeError, KeyError) as exc:
            failures.append({
                "base_asset": asset,
                "bitget_symbol": bitget_symbol,
                "mexc_symbol": mexc_symbol,
                "error": f"{type(exc).__name__}: {exc}",
            })

    ordered = sorted(by_key.values(), key=lambda row: (row["base_asset"], row["bar_start_ms"]))
    temporary = data_path.with_suffix(".jsonl.tmp")
    temporary.write_text(
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in ordered),
        encoding="utf-8",
    )
    temporary.replace(data_path)
    state = {
        "schema_version": 1,
        "lookback_days": lookback_days,
        "full_backfill_completed_assets": sorted(completed),
        "updated_at_utc": datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat(),
    }
    status_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {
        "status": "partial_with_failures" if failures else "success",
        "universe_pairs": len(universe),
        "pairs_fetched": fetched_pairs,
        "assets_updated": updated_assets,
        "matched_completed_daily_bars_added": matched_bars,
        "rejected_nonpositive_volume_pairs": rejected_nonpositive_volume,
        "rejected_price_scale_pairs": rejected_price_scale,
        "total_daily_observations": len(ordered),
        "assets_with_full_backfill_attempt_completed": len(completed),
        "failures": failures[:100],
        "data_file": str(data_path),
    }
    (state_dir / "daily_basis_capture_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    if not ordered:
        raise RuntimeError("no matched completed daily Bitget–MEXC basis observations are available")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe-csv", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    args = parser.parse_args(argv)
    try:
        summary = capture_daily_basis(
            universe_csv=args.universe_csv,
            state_dir=args.state_dir,
            lookback_days=args.lookback_days,
        )
    except (OSError, ValueError, RuntimeError, PublicApiError) as exc:
        print(f"DAILY_BASIS_CAPTURE_FAILED: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
