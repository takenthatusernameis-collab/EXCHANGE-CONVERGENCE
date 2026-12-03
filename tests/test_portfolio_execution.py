import csv
import hashlib
import json
import math
import pytest
from decimal import Decimal as D

from exchange_convergence.execution import BookFill
from exchange_convergence.models import OrderSide
from exchange_convergence.paper import PaperLedger, PaperPosition
from exchange_convergence.portfolio_execution import (
    _funding_forecast,
    _read_clock_calibrations,
    build_candidate_authorization,
    build_exit_plan,
)


def _write_common_inputs(
    tmp_path, now_ms, bitget_qty_step="0.000001", mexc_qty_step="0.000001"
):
    depth = tmp_path / "depth"
    depth.mkdir()
    with (depth / "common_universe.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["base_asset", "bitget_symbol", "mexc_symbol"])
        writer.writeheader()
        writer.writerow({"base_asset": "BTC", "bitget_symbol": "BTCUSDT", "mexc_symbol": "BTC_USDT"})
    with (depth / "venue_contract_inventory.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "exchange", "symbol", "min_order_qty_native", "contract_size_base",
            "min_notional_usdt", "taker_fee_rate", "qty_step_native",
        ])
        writer.writeheader()
        writer.writerow({
            "exchange": "bitget", "symbol": "BTCUSDT", "min_order_qty_native": "0.001",
            "contract_size_base": "1", "min_notional_usdt": "1", "taker_fee_rate": "0.0001", "qty_step_native": bitget_qty_step,
        })
        writer.writerow({
            "exchange": "mexc", "symbol": "BTC_USDT", "min_order_qty_native": "0.001",
            "contract_size_base": "1", "min_notional_usdt": "1", "taker_fee_rate": "0.0001", "qty_step_native": mexc_qty_step,
        })
    snapshots = []
    for exchange, symbol, bid, ask in (
        ("bitget", "BTCUSDT", "102", "102.02"),
        ("mexc", "BTC_USDT", "100", "100.02"),
    ):
        snapshots.append({
            "exchange": exchange,
            "symbol": symbol,
            "exchange_timestamp_ms": now_ms - 100,
            "received_timestamp_ms": now_ms - 50,
            "bids": [[bid, "2", "2"]],
            "asks": [[ask, "2", "2"]],
        })
    (depth / "depth_snapshots.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8"
    )
    (depth / "summary.json").write_text(json.dumps({
        "clock_calibrations": {
            "bitget": {"offset_ms": 0, "uncertainty_ms": 10},
            "mexc": {"offset_ms": 0, "uncertainty_ms": 10},
        }
    }), encoding="utf-8")
    return depth


def test_clock_calibration_requires_explicit_offsets_and_uncertainty():
    with pytest.raises(ValueError, match="explicit Bitget and MEXC clock calibrations"):
        _read_clock_calibrations({})

    with pytest.raises(ValueError, match="explicit mexc clock calibration is missing"):
        _read_clock_calibrations({
            "clock_calibrations": {
                "bitget": {"offset_ms": 0, "uncertainty_ms": 1}
            }
        })

    with pytest.raises(ValueError, match="bitget clock offset is missing or invalid"):
        _read_clock_calibrations({
            "clock_calibrations": {
                "bitget": {"uncertainty_ms": 1},
                "mexc": {"offset_ms": 0, "uncertainty_ms": 1},
            }
        })

    assert _read_clock_calibrations({
        "clock_calibrations": {
            "bitget": {"offset_ms": -12, "uncertainty_ms": 1.2},
            "mexc": {"offset_ms": 5, "uncertainty_ms": 2},
        }
    }) == (-12, 5, 2, 2)


def _write_funding(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_funding_forecast_respects_next_rate_update_vs_next_settlement():
    now = 1_700_000_000_000
    rows = []
    for venue, symbol, historical_rate, current_rate, reference_kind, reference_ms in (
        ("bitget", "BTCUSDT", "0.00005", "0.0001", "next_rate_update", now + 30 * 60_000),
        ("mexc", "BTC_USDT", "0.00001", "0.00002", "next_settlement", now + 60 * 60_000),
    ):
        for index in range(8):
            rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": now - (31 - index * 4) * 3_600_000,
                "funding_rate": historical_rate,
            })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "record_type": "current_estimate", "captured_at_ms": now,
            "funding_interval_hours": "4", "funding_rate": current_rate,
            "funding_time_reference_kind": reference_kind,
            "funding_time_reference_ms": reference_ms,
        })
    cash, uncertainty, detail = _funding_forecast(
        rows, asset="BTC", bitget_symbol="BTCUSDT", mexc_symbol="BTC_USDT",
        rich_venue="bitget", horizon_hours=24, notional_usdt=D("10"), now_ms=now,
    )
    assert detail["bitget"]["settlements"] == 6
    assert detail["mexc"]["settlements"] == 6
    assert detail["bitget"]["current_rate_applied"] is False
    assert detail["mexc"]["current_rate_applied"] is True
    assert cash == D("0.0023")
    assert uncertainty == 0


@pytest.mark.parametrize(
    ("bitget_qty_step", "mexc_qty_step", "minimum_paired_notional"),
    [
        ("0.0098", "0.006", D("89.98")),
        # A coarse Bitget quantity grid reduces its executable leg to $76.50.
        # MEXC must be rounded down to that real capacity and re-priced, even
        # though the matched pair uses less than 90% of the theoretical cap.
        ("0.25", "0.01", D("75")),
    ],
)
def test_candidate_authorization_joins_forecast_books_funding_and_all_costs(
    tmp_path, bitget_qty_step, mexc_qty_step, minimum_paired_notional,
):
    now = 1_700_000_000_000
    depth = _write_common_inputs(
        tmp_path, now, bitget_qty_step=bitget_qty_step, mexc_qty_step=mexc_qty_step
    )
    funding_path = tmp_path / "funding.jsonl"
    funding_rows = []
    for venue, symbol, rate in (
        ("bitget", "BTCUSDT", "0.00001"),
        ("mexc", "BTC_USDT", "0.00001"),
    ):
        for index in range(8):
            funding_rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": now - (index + 1) * 4 * 3_600_000,
                "funding_rate": rate,
            })
        funding_rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "source": "public_current_funding_endpoint", "record_type": "current_estimate",
            "captured_at_ms": now, "funding_interval_hours": "4", "funding_rate": rate,
        })
    _write_funding(funding_path, funding_rows)
    research_path = tmp_path / "research.jsonl"
    current_spread = 100 * math.log(102.01 / 100.01)
    research_rows = [
        {
            "base_asset": "BTC", "observed_at_ms": now - (40 - index) * 60_000,
            "signed_spread_100_ln": str(current_spread + (index - 39) * 0.00001),
            "bitget_mid": str(100 * math.exp((current_spread + (index - 39) * 0.00001) / 100)),
            "mexc_mid": "100", "bitget_book_age_ms": 1000,
            "mexc_book_age_ms": 1200, "source_timestamp_skew_ms": 500,
            "quality_pass": True,
        }
        for index in range(40)
    ]
    research_path.write_text(
        "".join(json.dumps(row) + "\n" for row in research_rows), encoding="utf-8"
    )
    candidate = {
        "holdout_validated": True, "rich_venue": "bitget", "horizon_hours": 24,
        "latest_observed_at_ms": now - 60_000,
        "latest_signed_spread_100_ln": current_spread,
        "model_id": "test-model", "holdout_probability_calibrated": 0.8,
        "conservative_convergence_probability": 0.7,
        "scenarios": [
            {"name": "convergence", "probability": 0.7, "gross_pnl_per_10_usdt_leg": 0.5},
            {"name": "adverse_expansion", "probability": 0.2, "gross_pnl_per_10_usdt_leg": -0.2},
            {"name": "other", "probability": 0.1, "gross_pnl_per_10_usdt_leg": 0.1},
        ],
    }
    report = {
        "holdout_validated": True,
        "status": "validated_walk_forward_forecast",
        "training_cutoff_ms": now - 10_000_000,
        "holdout_start_ms": now - 9_000_000,
        "holdout_end_ms": now - 1_000,
        "holdout_event_count": 100,
        "holdout_independent_block_count": 20,
        "holdout_calibration_error": 0.05,
        "candidate_forecasts": {"BTC": candidate},
    }
    report["report_sha256"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    report["validated_at_ms"] = now - 100
    authorization, diagnostic = build_candidate_authorization(
        asset="BTC", candidate_forecast=candidate, forecast_report=report,
        depth_dir=depth, funding_observations_path=funding_path,
        research_observations_path=research_path, now_ms=now,
    )
    assert authorization.decision.approved
    assert authorization.frictions.entry_fees_usdt > 0
    assert authorization.frictions.exit_fees_usdt > 0
    assert authorization.frictions.capital_lockup_cost_usdt > 0
    assert authorization.frictions.legging_risk_reserve_usdt > 0
    assert diagnostic["sequential_execution_stress"]["entry_replay_complete"] is True
    assert diagnostic["requested_target_notional_per_leg_usdt"] == "100"
    assert D(diagnostic["target_notional_per_leg_usdt"]) <= D("99.99")
    assert diagnostic["balance_limited_sizing"] is True
    assert diagnostic["precision_limited_sizing"] is True
    assert diagnostic["quantity_grid_search"]["attempts"] >= 1
    paired_notional = D(diagnostic["quantity_grid_search"]["paired_executable_notional_usdt"])
    notional_gap = D(diagnostic["quantity_grid_search"]["notional_gap_usdt"])
    assert paired_notional >= minimum_paired_notional
    assert notional_gap <= paired_notional * D("0.01")
    assert diagnostic["venue_balances_usdt"] == {"bitget": "50", "mexc": "50"}

    # An exploratory trial proceeds without a model forecast or positive
    # expected-net-profit decision while preserving execution and accounting checks.
    observation = {
        "base_asset": "BTC",
        "quality_pass": True,
        "observed_at_ms": research_rows[-1]["observed_at_ms"],
        "signed_spread_100_ln": str(current_spread),
        "rich_venue": "bitget",
    }
    exploratory, exploratory_diagnostic = build_candidate_authorization(
        asset="BTC",
        candidate_forecast=None,
        forecast_report=None,
        candidate_observation=observation,
        depth_dir=depth,
        funding_observations_path=funding_path,
        research_observations_path=research_path,
        execution_risk_observations_path=research_path,
        now_ms=now,
    )
    assert exploratory.authorization_mode == "exploratory_paper_only"
    assert exploratory.forecast is None
    assert exploratory.decision is None
    assert exploratory_diagnostic["forecast_available"] is False
    assert exploratory_diagnostic["profitability_gate_applied"] is False
    assert exploratory_diagnostic["net_frictions_usdt"] is not None

    ledger_path = tmp_path / "exploratory-paper-ledger.jsonl"
    ledger = PaperLedger(ledger_path)
    ledger.book_entry(
        position_id="exploratory-cycle:BTC",
        symbol="BTC",
        entry_timestamp_ms=now,
        authorization=exploratory,
    )
    event = json.loads(ledger_path.read_text(encoding="utf-8").splitlines()[0])
    assert event["authorization_mode"] == "exploratory_paper_only"
    assert event["forecast"] is None
    assert event["profitability"] is None
    restored = PaperLedger(ledger_path)
    assert len(restored.open_positions) == 1
    assert restored.open_positions[0].symbol == "BTC"


def test_exit_plan_reconciles_funding_and_detects_convergence_target(tmp_path):
    now = 1_700_000_000_000
    depth = _write_common_inputs(tmp_path, now)
    snapshot_path = depth / "depth_snapshots.jsonl"
    snapshots = [json.loads(line) for line in snapshot_path.read_text().splitlines()]
    for snapshot in snapshots:
        if snapshot["exchange"] == "bitget":
            snapshot["bids"] = [["100.5", "2", "2"]]
            snapshot["asks"] = [["100.52", "2", "2"]]
    snapshot_path.write_text(
        "".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8"
    )
    entry_time = now - 5 * 3_600_000
    rows = []
    for venue, symbol, rate in (
        ("bitget", "BTCUSDT", "0.0001"),
        ("mexc", "BTC_USDT", "0.00005"),
    ):
        for index in range(8):
            rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": entry_time - 2 * 3_600_000 - index * 4 * 3_600_000,
                "funding_rate": rate,
            })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "source": "public_historical_funding_endpoint",
            "settlement_timestamp_ms": entry_time + 2 * 3_600_000,
            "funding_rate": rate,
        })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "record_type": "current_estimate", "captured_at_ms": now,
            "funding_interval_hours": "4", "funding_rate": rate,
        })
    funding_path = tmp_path / "funding.jsonl"
    _write_funding(funding_path, rows)
    rich_entry = BookFill(OrderSide.SELL, D("10") / D("102"), D("10"), D("102"), D("102"))
    cheap_entry = BookFill(OrderSide.BUY, D("10") / D("100"), D("10"), D("100"), D("100"))
    position = PaperPosition(
        position_id="paper-1", symbol="BTC", rich_venue="bitget",
        entry_timestamp_ms=entry_time, authorization=None,
        rich_entry_fill=rich_entry, cheap_entry_fill=cheap_entry,
        entry_fees_usdt=D("0.002"),
    )
    plan = build_exit_plan(
        position=position, depth_dir=depth,
        funding_observations_path=funding_path, now_ms=now,
    )
    assert plan.should_exit
    assert "50_percent_basis_convergence_target" in plan.reason
    assert plan.funding_cash_flow_usdt > 0
    assert plan.additional_costs_usdt > 0
    assert plan.mark_to_market_pnl_usdt is not None



def test_exit_plan_triggers_per_venue_margin_guard_even_when_other_leg_offsets_loss(tmp_path):
    now = 1_700_000_000_000
    depth = _write_common_inputs(tmp_path, now)
    snapshot_path = depth / "depth_snapshots.jsonl"
    snapshots = [json.loads(line) for line in snapshot_path.read_text().splitlines()]
    for snapshot in snapshots:
        if snapshot["exchange"] == "bitget":
            snapshot["bids"] = [["113.18", "2", "2"]]
            snapshot["asks"] = [["113.2", "2", "2"]]
        else:
            snapshot["bids"] = [["112", "2", "2"]]
            snapshot["asks"] = [["112.02", "2", "2"]]
    snapshot_path.write_text(
        "".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8"
    )
    entry_time = now - 5 * 3_600_000
    rows = []
    for venue, symbol, rate in (
        ("bitget", "BTCUSDT", "0.0001"),
        ("mexc", "BTC_USDT", "0.00005"),
    ):
        for index in range(8):
            rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": entry_time - 2 * 3_600_000 - index * 4 * 3_600_000,
                "funding_rate": rate,
            })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "source": "public_historical_funding_endpoint",
            "settlement_timestamp_ms": entry_time + 2 * 3_600_000,
            "funding_rate": rate,
        })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "record_type": "current_estimate", "captured_at_ms": now,
            "funding_interval_hours": "4", "funding_rate": rate,
        })
    funding_path = tmp_path / "funding.jsonl"
    _write_funding(funding_path, rows)
    rich_entry = BookFill(OrderSide.SELL, D("100") / D("102"), D("100"), D("102"), D("102"))
    cheap_entry = BookFill(OrderSide.BUY, D("1.0"), D("100"), D("100"), D("100"))
    position = PaperPosition(
        position_id="paper-margin-guard", symbol="BTC", rich_venue="bitget",
        entry_timestamp_ms=entry_time, authorization=None,
        rich_entry_fill=rich_entry, cheap_entry_fill=cheap_entry,
        entry_fees_usdt=D("0.02"),
    )
    plan = build_exit_plan(
        position=position, depth_dir=depth,
        funding_observations_path=funding_path, now_ms=now,
    )
    assert plan.rich_leg_mark_to_market_pnl_usdt < D("-10")
    assert plan.cheap_leg_mark_to_market_pnl_usdt > D("10")
    assert plan.mark_to_market_pnl_usdt > D("-1")
    assert plan.per_venue_margin_loss_guard_usdt == D("-10.00")
    assert plan.should_exit
    assert "rich_venue_margin_loss_guard" in plan.reason



def test_latest_book_cache_invalidates_when_depth_file_changes(tmp_path):
    from exchange_convergence.portfolio_execution import _load_latest_books

    path = tmp_path / "depth_snapshots.jsonl"
    row = {
        "exchange": "bitget",
        "symbol": "BTCUSDT",
        "exchange_timestamp_ms": 1000,
        "received_timestamp_ms": 1000,
        "bids": [["100", "1", "1"]],
        "asks": [["101", "1", "1"]],
    }
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    first = _load_latest_books(path)[("bitget", "BTCUSDT")]
    row["received_timestamp_ms"] = 2000
    row["exchange_timestamp_ms"] = 2000
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    second = _load_latest_books(path)[("bitget", "BTCUSDT")]

    assert first.received_timestamp_ms == 1000
    assert second.received_timestamp_ms == 2000
