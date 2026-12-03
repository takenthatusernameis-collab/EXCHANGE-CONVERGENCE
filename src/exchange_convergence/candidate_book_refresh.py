"""Refresh forecast candidates with paired public REST executable books."""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

from .adapters import BitgetPublicAdapter, MexcPublicAdapter
from .funding_capture import capture_current_funding_for_venue
from .models import Exchange, OrderBook
from .stream_capture import measure_clock_calibration

MAX_BOOK_AGE_MS = 15_000
MAX_SOURCE_SKEW_MS = 10_000
MAX_EXECUTION_CANDIDATES = 8


def _finite_rank_value(candidate: dict[str, Any], key: str, default: float) -> float:
    try:
        value = float(candidate.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _candidate_priority(
    asset: str, candidate: dict[str, Any]
) -> tuple[float, float, float, str]:
    """Prioritize the bounded execution queue; never act as an entry cutoff."""
    gross = _finite_rank_value(candidate, "expected_gross_pnl_per_10_usdt_leg", -1.0e30)
    probability = _finite_rank_value(candidate, "conservative_convergence_probability", -1.0)
    spread = abs(_finite_rank_value(candidate, "latest_signed_spread_100_ln", 0.0))
    return gross, probability, spread, asset


def _write_snapshot(handle, book: OrderBook) -> None:
    handle.write(json.dumps({
        "exchange": book.exchange.value,
        "symbol": book.symbol,
        "exchange_timestamp_ms": book.exchange_timestamp_ms,
        "received_timestamp_ms": book.received_timestamp_ms,
        "bids": [
            [str(level.price), str(level.quantity_base), str(level.quantity_base)]
            for level in book.bids
        ],
        "asks": [
            [str(level.price), str(level.quantity_base), str(level.quantity_base)]
            for level in book.asks
        ],
        "source": "candidate_scoped_public_rest_refresh",
    }, sort_keys=True, separators=(",", ":")) + "\n")


def refresh_candidate_books(
    *,
    forecast_report: Path,
    depth_dir: Path,
    output_dir: Path,
    bitget_adapter: Any | None = None,
    mexc_adapter: Any | None = None,
    clock_calibrations: dict[str, Any] | None = None,
    funding_observations_path: Path | None = None,
    open_positions_path: Path | None = None,
    now_ms: int | None = None,
    max_execution_candidates: int = MAX_EXECUTION_CANDIDATES,
) -> dict[str, Any]:
    report = json.loads(forecast_report.read_text(encoding="utf-8"))
    candidates = report.get("candidate_forecasts", {})
    if not isinstance(candidates, dict):
        raise ValueError("candidate forecast map is malformed")
    if max_execution_candidates < 1:
        raise ValueError("max_execution_candidates must be at least one")

    common_by_asset: dict[str, dict[str, str]] = {}
    with (depth_dir / "common_universe.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            common_by_asset[str(row["base_asset"]).upper()] = row

    bitget = bitget_adapter or BitgetPublicAdapter()
    mexc = mexc_adapter or MexcPublicAdapter()
    bitget_specs = {item.symbol: item for item in bitget.contracts()}
    mexc_specs = {item.symbol: item for item in mexc.contracts()}
    clocks = clock_calibrations or {
        "bitget": measure_clock_calibration(bitget, Exchange.BITGET, sample_count=3),
        "mexc": measure_clock_calibration(mexc, Exchange.MEXC, sample_count=3),
    }

    open_position_assets: list[str] = []
    if open_positions_path is not None and open_positions_path.exists():
        from .paper import PaperLedger

        open_position_assets = sorted({
            position.symbol.upper()
            for position in PaperLedger(open_positions_path).open_positions
        })

    output_dir.mkdir(parents=True, exist_ok=True)
    research_path = output_dir / "research_observations.jsonl"
    snapshot_path = depth_dir / "depth_snapshots.jsonl"

    def refresh_one(asset: str) -> dict[str, Any]:
        pair = common_by_asset.get(asset)
        if pair is None:
            return {"base_asset": asset, "status": "blocked", "reason": "candidate_missing_from_common_universe"}
        bitget_symbol = pair["bitget_symbol"]
        mexc_symbol = pair["mexc_symbol"]
        bitget_spec = bitget_specs.get(bitget_symbol)
        mexc_spec = mexc_specs.get(mexc_symbol)
        if bitget_spec is None or mexc_spec is None:
            return {"base_asset": asset, "status": "blocked", "reason": "candidate_contract_metadata_missing"}
        try:
            # Fetch venues concurrently and shortlist assets concurrently too.
            # This prevents early candidates' books aging while later candidates
            # are still being refreshed serially.
            with ThreadPoolExecutor(max_workers=2) as venue_pool:
                bitget_future = venue_pool.submit(bitget.depth, bitget_spec)
                mexc_future = venue_pool.submit(mexc.depth, mexc_spec)
                bitget_book, _ = bitget_future.result()
                mexc_book, _ = mexc_future.result()
            bitget_event_ms = clocks["bitget"].to_local_time_ms(bitget_book.exchange_timestamp_ms)
            mexc_event_ms = clocks["mexc"].to_local_time_ms(mexc_book.exchange_timestamp_ms)
            source_skew_ms = abs(bitget_event_ms - mexc_event_ms)
            receive_skew_ms = abs(bitget_book.received_timestamp_ms - mexc_book.received_timestamp_ms)
            bitget_mid = bitget_book.mid_price
            mexc_mid = mexc_book.mid_price
            spread = Decimal("100") * (bitget_mid / mexc_mid).ln()
            funding_rows: list[dict[str, Any]] = []
            funding_errors: list[str] = []
            if funding_observations_path is not None:
                with ThreadPoolExecutor(max_workers=2) as funding_pool:
                    funding_futures = {
                        "bitget": funding_pool.submit(
                            capture_current_funding_for_venue,
                            bitget, "bitget", asset, bitget_symbol,
                        ),
                        "mexc": funding_pool.submit(
                            capture_current_funding_for_venue,
                            mexc, "mexc", asset, mexc_symbol,
                        ),
                    }
                    for venue, future in funding_futures.items():
                        try:
                            funding_rows.append(future.result())
                        except Exception as exc:
                            funding_errors.append(
                                f"{venue}:{type(exc).__name__}:{exc}"
                            )
            observed_at_ms = now_ms or time.time_ns() // 1_000_000
            bitget_age_ms = observed_at_ms - bitget_event_ms
            mexc_age_ms = observed_at_ms - mexc_event_ms
            quality_pass = (
                0 <= bitget_age_ms <= MAX_BOOK_AGE_MS
                and 0 <= mexc_age_ms <= MAX_BOOK_AGE_MS
                and source_skew_ms <= MAX_SOURCE_SKEW_MS
                and receive_skew_ms <= MAX_SOURCE_SKEW_MS
            )
            research = {
                "source_type": "candidate_scoped_public_rest_refresh",
                "base_asset": asset,
                "observed_at_ms": observed_at_ms,
                "bitget_symbol": bitget_symbol,
                "mexc_symbol": mexc_symbol,
                "bitget_mid": str(bitget_mid),
                "mexc_mid": str(mexc_mid),
                "signed_spread_100_ln": str(spread),
                "bitget_book_age_ms": bitget_age_ms,
                "mexc_book_age_ms": mexc_age_ms,
                "source_timestamp_skew_ms": source_skew_ms,
                "quality_pass": quality_pass,
                "bitget_receive_timestamp_ms": bitget_book.received_timestamp_ms,
                "mexc_receive_timestamp_ms": mexc_book.received_timestamp_ms,
            }
            return {
                "base_asset": asset,
                "status": "refreshed" if quality_pass else "blocked",
                "bitget_book_age_ms": bitget_age_ms,
                "mexc_book_age_ms": mexc_age_ms,
                "source_timestamp_skew_ms": source_skew_ms,
                "receive_timestamp_skew_ms": receive_skew_ms,
                "quality_pass": quality_pass,
                "books": (bitget_book, mexc_book),
                "research": research,
                "funding_rows": funding_rows,
                "funding_errors": funding_errors,
                "funding_refresh_status": (
                    "complete" if funding_observations_path is None or len(funding_rows) == 2
                    else "partial"
                ),
            }
        except Exception as exc:
            return {
                "base_asset": asset,
                "status": "blocked",
                "reason": f"{type(exc).__name__}: {exc}",
            }

    candidate_by_asset = {
        str(key).upper(): value if isinstance(value, dict) else {}
        for key, value in candidates.items()
    }
    ranked_candidate_assets = sorted(
        candidate_by_asset,
        key=lambda asset: _candidate_priority(asset, candidate_by_asset[asset]),
    )
    selected_candidate_assets = ranked_candidate_assets[-max_execution_candidates:]
    selected_set = set(selected_candidate_assets)
    deferred_candidate_assets = [
        asset for asset in ranked_candidate_assets if asset not in selected_set
    ]
    open_position_set = set(open_position_assets)
    # Refresh open positions first, then the strongest new-entry candidates.
    # This keeps the final shortlist's books as recent as possible.
    assets = open_position_assets + [
        asset for asset in selected_candidate_assets if asset not in open_position_set
    ]
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(assets)))) as candidate_pool:
        results = list(candidate_pool.map(refresh_one, assets))

    diagnostics: list[dict[str, Any]] = []
    research_rows: list[dict[str, Any]] = []
    refreshed = 0
    funding_rows: list[dict[str, Any]] = []
    funding_errors: list[dict[str, str]] = []
    with snapshot_path.open("a", encoding="utf-8") as snapshots:
        for result in results:
            books = result.pop("books", None)
            research = result.pop("research", None)
            rows = result.pop("funding_rows", [])
            errors = result.pop("funding_errors", [])
            funding_rows.extend(rows)
            funding_errors.extend(
                {"base_asset": result.get("base_asset", ""), "error": error}
                for error in errors
            )
            if books is not None:
                _write_snapshot(snapshots, books[0])
                _write_snapshot(snapshots, books[1])
                refreshed += 1
            if research is not None:
                research_rows.append(research)
            diagnostics.append(result)

    with research_path.open("w", encoding="utf-8") as handle:
        for row in research_rows:
            handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")

    if funding_observations_path is not None:
        funding_observations_path.parent.mkdir(parents=True, exist_ok=True)
        existing_keys = set()
        if funding_observations_path.exists():
            with funding_observations_path.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        old = json.loads(line)
                        if old.get("record_type") == "current_estimate":
                            existing_keys.add((
                                str(old.get("venue")), str(old.get("symbol")),
                                int(old.get("captured_at_ms", 0) or 0),
                            ))
                    except (ValueError, TypeError, json.JSONDecodeError):
                        continue
        with funding_observations_path.open("a", encoding="utf-8") as handle:
            for row in funding_rows:
                key = (
                    str(row["venue"]), str(row["symbol"]),
                    int(row["captured_at_ms"]),
                )
                if key not in existing_keys:
                    handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
                    existing_keys.add(key)

    summary_path = depth_dir / "summary.json"
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        summary = {}
    summary["clock_calibrations"] = {
        venue: {
            "offset_ms": int(clocks[venue].offset_ms),
            "rtt_ms": int(clocks[venue].round_trip_ms),
            "uncertainty_ms": int(clocks[venue].uncertainty_ms),
        }
        for venue in ("bitget", "mexc")
    }
    summary["candidate_scoped_rest_refresh"] = {
        "candidate_count": len(candidates),
        "max_execution_candidates": max_execution_candidates,
        "selected_candidate_assets": selected_candidate_assets,
        "deferred_candidate_count": len(deferred_candidate_assets),
        "deferred_candidate_assets": deferred_candidate_assets,
        "selection_policy": (
            "descending expected gross PnL, conservative convergence probability, "
            "then absolute latest spread; prioritization only, not an entry gate"
        ),
        "open_position_assets": open_position_assets,
        "requested_asset_count": len(assets),
        "refreshed_count": refreshed,
        "quality_pass_count": sum(row["quality_pass"] for row in research_rows),
        "funding_refresh_count": len(funding_rows),
        "funding_refresh_complete": (
            funding_observations_path is None
            or (len(funding_rows) == 2 * len(assets) and not funding_errors)
        ),
        "funding_refresh_errors": funding_errors,
        "diagnostics": diagnostics,
        "public_read_only": True,
    }
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    result = {
        "candidate_count": len(candidates),
        "max_execution_candidates": max_execution_candidates,
        "selected_candidate_assets": selected_candidate_assets,
        "deferred_candidate_count": len(deferred_candidate_assets),
        "deferred_candidate_assets": deferred_candidate_assets,
        "open_position_assets": open_position_assets,
        "requested_asset_count": len(assets),
        "refreshed_count": refreshed,
        "quality_pass_count": sum(row["quality_pass"] for row in research_rows),
        "funding_refresh_count": len(funding_rows),
        "funding_refresh_complete": (
            funding_observations_path is None
            or (len(funding_rows) == 2 * len(assets) and not funding_errors)
        ),
        "funding_refresh_errors": funding_errors,
        "diagnostics": diagnostics,
        "research_observations_path": str(research_path),
        "paper_trading": False,
    }
    (output_dir / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forecast-report", type=Path, required=True)
    parser.add_argument("--depth-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--funding-observations", type=Path)
    parser.add_argument("--open-positions", type=Path)
    parser.add_argument("--max-execution-candidates", type=int, default=MAX_EXECUTION_CANDIDATES)
    args = parser.parse_args(argv)
    print(json.dumps(refresh_candidate_books(
        forecast_report=args.forecast_report,
        depth_dir=args.depth_dir,
        output_dir=args.output_dir,
        funding_observations_path=args.funding_observations,
        open_positions_path=args.open_positions,
        max_execution_candidates=args.max_execution_candidates,
    ), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
