"""Produce a complete common-universe audit and paired depth diagnostic sample.

Run:
    python -m exchange_convergence.audit --output-dir audit-output

Only public unauthenticated market-data endpoints are called. No credentials,
private endpoints, order placement or transfer functionality exists here.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from .adapters import (
    BitgetPublicAdapter,
    MexcPublicAdapter,
    PublicApiError,
    TickerSnapshot,
)
from .models import ContractSpec, OrderBook
from .universe import CommonContract, UniverseBuild, build_common_universe


def _decimal_text(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def _iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _contract_row(pair: CommonContract) -> dict[str, Any]:
    b, m = pair.bitget, pair.mexc
    return {
        "base_asset": pair.base_asset,
        "quote_asset": pair.quote_asset,
        "settle_asset": pair.settle_asset,
        "bitget_symbol": b.symbol,
        "mexc_symbol": m.symbol,
        "bitget_status": b.status,
        "mexc_status": m.status,
        "bitget_api_trading_allowed": b.api_trading_allowed,
        "mexc_api_trading_allowed": m.api_trading_allowed,
        "bitget_quantity_unit": b.quantity_unit.value,
        "bitget_min_order_qty_native": _decimal_text(b.min_order_qty),
        "bitget_qty_step_native": _decimal_text(b.qty_step),
        "bitget_contract_size_base": _decimal_text(b.contract_size_base),
        "bitget_min_notional_usdt": _decimal_text(b.min_notional_usdt),
        "bitget_tick_size": _decimal_text(b.tick_size),
        "bitget_maker_fee_rate": _decimal_text(b.maker_fee_rate),
        "bitget_taker_fee_rate": _decimal_text(b.taker_fee_rate),
        "mexc_quantity_unit": m.quantity_unit.value,
        "mexc_min_order_qty_native": _decimal_text(m.min_order_qty),
        "mexc_qty_step_native": _decimal_text(m.qty_step),
        "mexc_contract_size_base": _decimal_text(m.contract_size_base),
        "mexc_min_notional_usdt": _decimal_text(m.min_notional_usdt),
        "mexc_tick_size": _decimal_text(m.tick_size),
        "mexc_maker_fee_rate": _decimal_text(m.maker_fee_rate),
        "mexc_taker_fee_rate": _decimal_text(m.taker_fee_rate),
    }


def _qualifies_for_strategy_universe(spec: ContractSpec) -> bool:
    return (
        spec.is_perpetual
        and spec.is_linear
        and spec.quote_asset.upper() == "USDT"
        and spec.settle_asset.upper() == "USDT"
    )


def _contract_inventory_row(
    spec: ContractSpec,
    *,
    common_counterpart: str | None,
    ambiguous_keys: set[tuple[str, str, str, str, bool]],
    country_overlay: ContractSpec | None = None,
) -> dict[str, Any]:
    qualifies = _qualifies_for_strategy_universe(spec)
    if not spec.is_perpetual:
        status = "not_perpetual"
    elif not spec.is_linear:
        status = "not_linear"
    elif spec.quote_asset.upper() != "USDT":
        status = "quote_not_USDT"
    elif spec.settle_asset.upper() != "USDT":
        status = "settlement_not_USDT"
    elif spec.canonical_key in ambiguous_keys:
        status = "ambiguous_identity_quarantined"
    elif common_counterpart is None:
        status = "qualifies_on_this_venue_but_not_shared"
    else:
        status = "shared_common_universe"
    return {
        "exchange": spec.exchange.value,
        "symbol": spec.symbol,
        "base_asset": spec.base_asset,
        "quote_asset": spec.quote_asset,
        "settle_asset": spec.settle_asset,
        "is_perpetual": spec.is_perpetual,
        "is_linear": spec.is_linear,
        "quantity_unit": spec.quantity_unit.value,
        "contract_size_base": _decimal_text(spec.contract_size_base),
        "min_order_qty_native": _decimal_text(spec.min_order_qty),
        "qty_step_native": _decimal_text(spec.qty_step),
        "min_notional_usdt": _decimal_text(spec.min_notional_usdt),
        "tick_size": _decimal_text(spec.tick_size),
        "maker_fee_rate": _decimal_text(spec.maker_fee_rate),
        "taker_fee_rate": _decimal_text(spec.taker_fee_rate),
        "status": spec.status,
        "api_trading_allowed": spec.api_trading_allowed,
        "country_overlay_present": country_overlay is not None,
        "country_overlay_status": country_overlay.status if country_overlay else "",
        "country_overlay_api_trading_allowed": (
            country_overlay.api_trading_allowed if country_overlay else ""
        ),
        "qualified_usdt_linear_perpetual": qualifies,
        "common_counterpart_symbol": common_counterpart or "",
        "qualification_or_matching_status": status,
    }


def _ticker_row(
    pair: CommonContract,
    b: TickerSnapshot | None,
    m: TickerSnapshot | None,
    *,
    max_ticker_skew_ms: int,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "base_asset": pair.base_asset,
        "bitget_symbol": pair.bitget.symbol,
        "mexc_symbol": pair.mexc.symbol,
        "bitget_status": pair.bitget.status,
        "mexc_status": pair.mexc.status,
        "metadata_tradable_on_both_venues": (
            pair.bitget.api_trading_allowed and pair.mexc.api_trading_allowed
        ),
        "market_data_present_on_both_venues": b is not None and m is not None,
        "ticker_timestamp_skew_ms": "",
        "ticker_receive_skew_ms": "",
        "bitget_received_timestamp_ms": "",
        "mexc_received_timestamp_ms": "",
        "bitget_turnover_24h_usdt": "",
        "mexc_turnover_24h_usdt": "",
        "weaker_venue_turnover_24h_usdt": "",
        "bitget_bid": "",
        "bitget_ask": "",
        "mexc_bid": "",
        "mexc_ask": "",
        "bitget_mid": "",
        "mexc_mid": "",
        "signed_log_mid_spread_pct": "",
        "richer_venue": "",
        "gross_executable_entry_edge_pct": "",
        "ticker_data_quality": "missing_ticker",
        # Thresholds are deliberately not invented. This is not a final
        # liquidity/depth eligibility label.
        "eligibility_status": "not_assessed_thresholds_not_configured",
    }
    if b is None or m is None:
        return row

    skew = abs(b.timestamp_ms - m.timestamp_ms)
    receive_skew = abs(b.received_timestamp_ms - m.received_timestamp_ms)
    b_mid, m_mid = b.mid, m.mid
    spread = Decimal("100") * (b_mid / m_mid).ln()
    if spread > 0:
        rich_venue = "bitget"
        executable_edge = Decimal("100") * (b.bid / m.ask - Decimal("1"))
    elif spread < 0:
        rich_venue = "mexc"
        executable_edge = Decimal("100") * (m.bid / b.ask - Decimal("1"))
    else:
        rich_venue = "equal"
        executable_edge = Decimal("0")

    row.update(
        {
            "ticker_timestamp_skew_ms": skew,
            "ticker_receive_skew_ms": receive_skew,
            "bitget_received_timestamp_ms": b.received_timestamp_ms,
            "mexc_received_timestamp_ms": m.received_timestamp_ms,
            "bitget_turnover_24h_usdt": _decimal_text(b.turnover_24h_usdt),
            "mexc_turnover_24h_usdt": _decimal_text(m.turnover_24h_usdt),
            "weaker_venue_turnover_24h_usdt": _decimal_text(
                min(b.turnover_24h_usdt, m.turnover_24h_usdt)
            ),
            "bitget_bid": _decimal_text(b.bid),
            "bitget_ask": _decimal_text(b.ask),
            "mexc_bid": _decimal_text(m.bid),
            "mexc_ask": _decimal_text(m.ask),
            "bitget_mid": _decimal_text(b_mid),
            "mexc_mid": _decimal_text(m_mid),
            "signed_log_mid_spread_pct": _decimal_text(spread),
            "richer_venue": rich_venue,
            "gross_executable_entry_edge_pct": _decimal_text(executable_edge),
            "ticker_data_quality": (
                "pass" if skew <= max_ticker_skew_ms else "cross_venue_timestamp_skew"
            ),
        }
    )
    return row


def _book_record(
    pair: CommonContract,
    bitget_book: OrderBook | None,
    mexc_book: OrderBook | None,
    *,
    raw_bitget: Any = None,
    raw_mexc: Any = None,
    error: str = "",
) -> dict[str, Any]:
    def levels(book: OrderBook | None, side: str) -> list[list[str]]:
        if book is None:
            return []
        rows = book.bids if side == "bids" else book.asks
        return [[_decimal_text(x.price), _decimal_text(x.quantity_base)] for x in rows]

    return {
        "captured_at_utc": _iso_utc(),
        "base_asset": pair.base_asset,
        "bitget_symbol": pair.bitget.symbol,
        "mexc_symbol": pair.mexc.symbol,
        "bitget_exchange_timestamp_ms": (
            bitget_book.exchange_timestamp_ms if bitget_book else None
        ),
        "bitget_received_timestamp_ms": (
            bitget_book.received_timestamp_ms if bitget_book else None
        ),
        "mexc_exchange_timestamp_ms": (
            mexc_book.exchange_timestamp_ms if mexc_book else None
        ),
        "mexc_received_timestamp_ms": (
            mexc_book.received_timestamp_ms if mexc_book else None
        ),
        "bitget_book_age_ms": (
            bitget_book.received_timestamp_ms - bitget_book.exchange_timestamp_ms
            if bitget_book else None
        ),
        "mexc_book_age_ms": (
            mexc_book.received_timestamp_ms - mexc_book.exchange_timestamp_ms
            if mexc_book else None
        ),
        "exchange_timestamp_skew_ms": (
            abs(bitget_book.exchange_timestamp_ms - mexc_book.exchange_timestamp_ms)
            if bitget_book and mexc_book else None
        ),
        "receive_timestamp_skew_ms": (
            abs(bitget_book.received_timestamp_ms - mexc_book.received_timestamp_ms)
            if bitget_book and mexc_book else None
        ),
        "bitget_bids_base_qty": levels(bitget_book, "bids"),
        "bitget_asks_base_qty": levels(bitget_book, "asks"),
        "mexc_bids_base_qty": levels(mexc_book, "bids"),
        "mexc_asks_base_qty": levels(mexc_book, "asks"),
        "raw_bitget_response": raw_bitget,
        "raw_mexc_response": raw_mexc,
        "capture_error": error,
    }


def run_audit(
    *,
    output_dir: Path,
    depth_sample_size: int = 0,
    max_ticker_skew_ms: int = 60_000,
    max_book_age_ms: int = 120_000,
    max_book_skew_ms: int = 60_000,
) -> dict[str, Any]:
    if depth_sample_size < 0 or depth_sample_size > 500:
        raise ValueError("depth_sample_size must be between 0 and 500")
    if min(max_ticker_skew_ms, max_book_age_ms, max_book_skew_ms) < 0:
        raise ValueError("timestamp tolerances must be non-negative")

    output_dir.mkdir(parents=True, exist_ok=True)
    started_at = _iso_utc()
    bitget = BitgetPublicAdapter()
    mexc = MexcPublicAdapter()

    # Each endpoint returns the full current listing/ticker set, avoiding a
    # per-symbol discovery blind spot at this stage.
    bitget_contracts = bitget.contracts()
    mexc_contracts = mexc.contracts()
    # Keep the country-aware MEXC listing/permission response separate from
    # the broader contract catalog; the latter defines universe membership.
    mexc_country_contracts = mexc.country_contracts()
    mexc_country_by_symbol = {
        spec.symbol: spec for spec in mexc_country_contracts
    }
    bitget_ticker_issues: list[dict[str, str]] = []
    mexc_ticker_issues: list[dict[str, str]] = []
    # Sequential calls were retained after a live comparison showed lower
    # exchange-event timestamp skew than concurrent requests. Both receipt
    # times and exchange timestamps are exported so this can be re-evaluated.
    bitget_tickers = bitget.tickers(bitget_ticker_issues)
    mexc_tickers = mexc.tickers(mexc_ticker_issues)
    ticker_parse_issues = bitget_ticker_issues + mexc_ticker_issues

    universe: UniverseBuild = build_common_universe(bitget_contracts, mexc_contracts)
    common_rows = [_contract_row(pair) for pair in universe.common]
    counterpart_by_bitget = {
        pair.bitget.symbol: pair.mexc.symbol for pair in universe.common
    }
    counterpart_by_mexc = {
        pair.mexc.symbol: pair.bitget.symbol for pair in universe.common
    }
    ambiguous_keys = set(universe.ambiguous_keys)
    all_contract_inventory = [
        _contract_inventory_row(
            spec,
            common_counterpart=(
                counterpart_by_bitget.get(spec.symbol)
                if spec.exchange.value == "bitget"
                else counterpart_by_mexc.get(spec.symbol)
            ),
            ambiguous_keys=ambiguous_keys,
            country_overlay=(
                mexc_country_by_symbol.get(spec.symbol)
                if spec.exchange.value == "mexc"
                else None
            ),
        )
        for spec in (*bitget_contracts, *mexc_contracts)
    ]
    qualifying_inventory = [
        row for row in all_contract_inventory
        if row["qualified_usdt_linear_perpetual"]
    ]

    unmatched_rows: list[dict[str, Any]] = []
    for exchange, rows in (
        ("bitget", universe.unmatched_bitget),
        ("mexc", universe.unmatched_mexc),
    ):
        for spec in rows:
            unmatched_rows.append(
                {
                    "exchange": exchange,
                    "symbol": spec.symbol,
                    "base_asset": spec.base_asset,
                    "quote_asset": spec.quote_asset,
                    "settle_asset": spec.settle_asset,
                    "status": spec.status,
                    "reason": "no unique economically matching USDT linear perpetual on other venue",
                }
            )
    for key in universe.ambiguous_keys:
        unmatched_rows.append(
            {
                "exchange": "both",
                "symbol": "",
                "base_asset": key[0],
                "quote_asset": key[1],
                "settle_asset": key[2],
                "status": "",
                "reason": "ambiguous duplicate canonical contract identity; quarantined",
            }
        )

    snapshot_rows = [
        _ticker_row(
            pair,
            bitget_tickers.get(pair.bitget.symbol),
            mexc_tickers.get(pair.mexc.symbol),
            max_ticker_skew_ms=max_ticker_skew_ms,
        )
        for pair in universe.common
    ]

    # This is a diagnostic depth sample, not the trading universe. The sample
    # is ranked by the weaker venue's 24h turnover to avoid selecting on one
    # exchange's liquidity alone. No contract is removed from common_rows.
    turnover_by_base: dict[str, Decimal] = {}
    pair_by_base = {pair.base_asset: pair for pair in universe.common}
    for pair in universe.common:
        bt = bitget_tickers.get(pair.bitget.symbol)
        mt = mexc_tickers.get(pair.mexc.symbol)
        if bt is not None and mt is not None:
            turnover_by_base[pair.base_asset] = min(
                bt.turnover_24h_usdt, mt.turnover_24h_usdt
            )
    sample_bases = [
        base
        for base, _ in sorted(
            turnover_by_base.items(), key=lambda item: item[1], reverse=True
        )[:depth_sample_size]
    ]

    depth_errors: list[dict[str, str]] = []
    depth_skews: list[int] = []
    valid_depth_pairs = 0
    depth_bitget_quality_fail_count = 0
    depth_mexc_quality_fail_count = 0
    depth_skew_fail_count = 0
    depth_receive_skews: list[int] = []
    depth_path = output_dir / "paired_depth.jsonl.gz"
    with gzip.open(depth_path, "wt", encoding="utf-8") as handle:
        for base in sample_bases:
            pair = pair_by_base[base]
            b_book: OrderBook | None = None
            m_book: OrderBook | None = None
            raw_b: Any = None
            raw_m: Any = None
            errors: list[str] = []
            try:
                b_book, raw_b = bitget.depth(pair.bitget)
            except Exception as exc:  # each contract failure is retained, not hidden
                errors.append(f"bitget: {type(exc).__name__}: {exc}")
            try:
                m_book, raw_m = mexc.depth(pair.mexc)
            except Exception as exc:
                errors.append(f"mexc: {type(exc).__name__}: {exc}")

            pair_quality = "incomplete"
            if b_book is not None and m_book is not None:
                quality_errors: list[str] = []
                try:
                    b_book.validate(max_age_ms=max_book_age_ms)
                except ValueError as exc:
                    depth_bitget_quality_fail_count += 1
                    quality_errors.append(f"Bitget book: {exc}")
                try:
                    m_book.validate(max_age_ms=max_book_age_ms)
                except ValueError as exc:
                    depth_mexc_quality_fail_count += 1
                    quality_errors.append(f"MEXC book: {exc}")

                skew = abs(
                    b_book.exchange_timestamp_ms - m_book.exchange_timestamp_ms
                )
                receive_skew = abs(
                    b_book.received_timestamp_ms - m_book.received_timestamp_ms
                )
                depth_skews.append(skew)
                depth_receive_skews.append(receive_skew)
                if skew > max_book_skew_ms:
                    depth_skew_fail_count += 1
                    quality_errors.append(
                        f"cross-venue book timestamp skew {skew}ms exceeds "
                        f"{max_book_skew_ms}ms"
                    )

                if quality_errors:
                    errors.extend(f"quality: {item}" for item in quality_errors)
                    pair_quality = "failed_quality_gate"
                else:
                    pair_quality = "pass"
                    valid_depth_pairs += 1

            record = _book_record(
                pair,
                b_book,
                m_book,
                raw_bitget=raw_b,
                raw_mexc=raw_m,
                error="; ".join(errors),
            )
            record["paired_depth_quality"] = pair_quality
            handle.write(json.dumps(record, separators=(",", ":"), default=str) + "\n")
            if errors:
                depth_errors.append({"base_asset": base, "error": "; ".join(errors)})

    _write_csv(
        output_dir / "all_exchange_contract_inventory.csv",
        list(all_contract_inventory[0].keys()) if all_contract_inventory else [
            "exchange", "symbol", "qualified_usdt_linear_perpetual"
        ],
        all_contract_inventory,
    )
    _write_csv(
        output_dir / "qualifying_perpetual_inventory.csv",
        list(qualifying_inventory[0].keys()) if qualifying_inventory else [
            "exchange", "symbol", "qualified_usdt_linear_perpetual"
        ],
        qualifying_inventory,
    )
    country_inventory_rows = [
        _contract_inventory_row(
            spec,
            common_counterpart=counterpart_by_mexc.get(spec.symbol),
            ambiguous_keys=ambiguous_keys,
        )
        for spec in mexc_country_contracts
    ]
    _write_csv(
        output_dir / "mexc_country_contract_inventory.csv",
        list(country_inventory_rows[0].keys()) if country_inventory_rows else [
            "exchange", "symbol", "qualified_usdt_linear_perpetual"
        ],
        country_inventory_rows,
    )
    _write_csv(
        output_dir / "common_universe.csv",
        list(common_rows[0].keys()) if common_rows else [
            "base_asset", "bitget_symbol", "mexc_symbol"
        ],
        common_rows,
    )
    _write_csv(
        output_dir / "unmatched_and_quarantined.csv",
        [
            "exchange", "symbol", "base_asset", "quote_asset",
            "settle_asset", "status", "reason",
        ],
        unmatched_rows,
    )
    _write_csv(
        output_dir / "market_snapshot.csv",
        list(snapshot_rows[0].keys()) if snapshot_rows else [
            "base_asset", "bitget_symbol", "mexc_symbol", "ticker_data_quality"
        ],
        snapshot_rows,
    )
    _write_csv(
        output_dir / "ticker_parse_issues.csv",
        ["exchange", "symbol", "error", "available_fields"],
        ticker_parse_issues,
    )

    # Keep raw exchange payloads only in the normalized/parsed form here. The
    # raw book responses are embedded in paired_depth.jsonl.gz for sampled rows.
    with gzip.open(output_dir / "parsed_market_inputs.json.gz", "wt", encoding="utf-8") as handle:
        serializable = {
            "captured_at_utc": started_at,
            "bitget_contracts": [
                _contract_spec_json(x) for x in bitget_contracts
            ],
            "mexc_contracts": [
                _contract_spec_json(x) for x in mexc_contracts
            ],
            "bitget_tickers": [
                _ticker_json(x) for x in bitget_tickers.values()
            ],
            "mexc_tickers": [
                _ticker_json(x) for x in mexc_tickers.values()
            ],
        }
        handle.write(json.dumps(serializable, separators=(",", ":")))

    snapshot_skews = [
        int(row["ticker_timestamp_skew_ms"])
        for row in snapshot_rows
        if row["ticker_timestamp_skew_ms"] != ""
    ]
    ticker_receive_skews = [
        int(row["ticker_receive_skew_ms"])
        for row in snapshot_rows
        if row["ticker_receive_skew_ms"] != ""
    ]
    summary = {
        "started_at_utc": started_at,
        "completed_at_utc": _iso_utc(),
        "scope": "all returned USDT-quoted, USDT-settled, linear perpetuals on both venues",
        "bitget_contract_inventory_count": len(bitget_contracts),
        "mexc_contract_inventory_count": len(mexc_contracts),
        "mexc_country_contract_overlay_count": len(mexc_country_contracts),
        "mexc_global_catalog_symbols_not_returned_by_country_overlay_count": sum(
            1 for spec in mexc_contracts
            if spec.symbol not in mexc_country_by_symbol
        ),
        "mexc_country_overlay_symbols_not_in_global_catalog_count": sum(
            1 for spec in mexc_country_contracts
            if spec.symbol not in {item.symbol for item in mexc_contracts}
        ),
        "bitget_qualifying_usdt_linear_perpetual_count": sum(
            _qualifies_for_strategy_universe(spec) for spec in bitget_contracts
        ),
        "mexc_qualifying_usdt_linear_perpetual_count": sum(
            _qualifies_for_strategy_universe(spec) for spec in mexc_contracts
        ),
        "bitget_ticker_count": len(bitget_tickers),
        "mexc_ticker_count": len(mexc_tickers),
        "ticker_parse_issue_count": len(ticker_parse_issues),
        "ticker_parse_issue_sample": ticker_parse_issues[:25],
        "common_universe_count": len(universe.common),
        "unmatched_qualifying_bitget_count": len(universe.unmatched_bitget),
        "unmatched_qualifying_mexc_count": len(universe.unmatched_mexc),
        "unmatched_bitget_count": len(universe.unmatched_bitget),
        "unmatched_mexc_count": len(universe.unmatched_mexc),
        "ambiguous_identity_count": len(universe.ambiguous_keys),
        "common_with_both_tickers": sum(
            1 for row in snapshot_rows if row["market_data_present_on_both_venues"]
        ),
        "ticker_skew_over_threshold_count": sum(
            1 for row in snapshot_rows
            if row["ticker_data_quality"] == "cross_venue_timestamp_skew"
        ),
        "ticker_skew_ms_median": (
            statistics.median(snapshot_skews) if snapshot_skews else None
        ),
        "ticker_receive_skew_ms_median": (
            statistics.median(ticker_receive_skews) if ticker_receive_skews else None
        ),
        "depth_sample_selection": (
            "top common contracts by weaker-venue 24h turnover; diagnostic only"
        ),
        "inventory_policy": (
            "complete exchange-specific contract inventories are recorded first; "
            "only qualifying USDT-linear perpetuals are intersected for strategy use"
        ),
        "depth_sample_requested": depth_sample_size,
        "depth_sample_captured": len(sample_bases),
        "paired_depth_quality_pass_count": valid_depth_pairs,
        "paired_depth_quality_error_count": len(depth_errors),
        "paired_depth_timestamp_skew_ms_median": (
            statistics.median(depth_skews) if depth_skews else None
        ),
        "paired_depth_receive_skew_ms_median": (
            statistics.median(depth_receive_skews) if depth_receive_skews else None
        ),
        "paired_depth_bitget_stale_count": depth_bitget_quality_fail_count,
        "paired_depth_mexc_stale_count": depth_mexc_quality_fail_count,
        "paired_depth_exchange_timestamp_skew_fail_count": depth_skew_fail_count,
        "max_ticker_skew_ms": max_ticker_skew_ms,
        "max_book_age_ms": max_book_age_ms,
        "max_book_skew_ms": max_book_skew_ms,
        "liquidity_and_depth_eligibility": (
            "not assessed: minimum turnover and target-size depth thresholds "
            "have not been empirically selected"
        ),
        "important": (
            "A one-time REST depth snapshot sample is not a continuous paired "
            "order-book archive. No unsampled common contract was removed from "
            "the complete common universe."
        ),
        "depth_errors": depth_errors,
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    (output_dir / "README.txt").write_text(
        "Public-data audit outputs\n"
        "=========================\n"
        "all_exchange_contract_inventory.csv: all contract records returned by each venue endpoint, with MEXC country overlay fields.\n"
        "mexc_country_contract_inventory.csv: separate country-aware MEXC contract overlay.\n"
        "qualifying_perpetual_inventory.csv: per-venue USDT-linear perpetuals before intersection.\n"
        "common_universe.csv: complete intersection of qualifying USDT-linear perpetuals.\n"
        "unmatched_and_quarantined.csv: qualifying venue-only listings and ambiguous identities.\n"
        "ticker_parse_issues.csv: per-symbol ticker rows missing required fields or failing validation.\n"
        "market_snapshot.csv: paired all-ticker snapshot; log-mid spread and gross top-of-book entry edge.\n"
        "paired_depth.jsonl.gz: one-time REST depth sample; quantities normalized to base units.\n"
        "parsed_market_inputs.json.gz: parsed contract and ticker inputs for reproducibility.\n"
        "summary.json: counts, timestamp quality, errors and limitations.\n\n"
        "Important: the depth sample is selected by weaker-venue 24h turnover for diagnostics only.\n"
        "It is not the final eligible universe and unsampled common contracts remain in common_universe.csv.\n"
        "No minimum liquidity or depth threshold is asserted. No continuous WebSocket archive is\n"
        "created by this command. No private endpoint, credentials, order or transfer is used.\n",
        encoding="utf-8",
    )
    return summary


def _contract_spec_json(spec: ContractSpec) -> dict[str, Any]:
    result = asdict(spec)
    result["exchange"] = spec.exchange.value
    result["quantity_unit"] = spec.quantity_unit.value
    for key, value in list(result.items()):
        if isinstance(value, Decimal):
            result[key] = _decimal_text(value)
    return result


def _ticker_json(ticker: TickerSnapshot) -> dict[str, Any]:
    return {
        "exchange": ticker.exchange.value,
        "symbol": ticker.symbol,
        "bid": _decimal_text(ticker.bid),
        "ask": _decimal_text(ticker.ask),
        "last": _decimal_text(ticker.last),
        "turnover_24h_usdt": _decimal_text(ticker.turnover_24h_usdt),
        "timestamp_ms": ticker.timestamp_ms,
        "received_timestamp_ms": ticker.received_timestamp_ms,
        "bid_qty_native": _decimal_text(ticker.bid_qty_native),
        "ask_qty_native": _decimal_text(ticker.ask_qty_native),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("audit-output"))
    parser.add_argument("--depth-sample-size", type=int, default=0)
    parser.add_argument("--max-ticker-skew-ms", type=int, default=60_000)
    parser.add_argument("--max-book-age-ms", type=int, default=120_000)
    parser.add_argument("--max-book-skew-ms", type=int, default=60_000)
    args = parser.parse_args(argv)
    try:
        summary = run_audit(
            output_dir=args.output_dir,
            depth_sample_size=args.depth_sample_size,
            max_ticker_skew_ms=args.max_ticker_skew_ms,
            max_book_age_ms=args.max_book_age_ms,
            max_book_skew_ms=args.max_book_skew_ms,
        )
    except (PublicApiError, ValueError, OSError) as exc:
        print(f"AUDIT_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
