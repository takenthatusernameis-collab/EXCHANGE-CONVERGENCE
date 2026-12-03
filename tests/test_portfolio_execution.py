import csv
import hashlib
import json
import math
import pytest
from decimal import Decimal as D

from exchange_convergence.execution import BookFill
from exchange_convergence.models import OrderSide
from exchange_convergence.paper import PaperPosition
from exchange_convergence.portfolio_execution import (
    _margin_loss_guard_for_notional,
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
    for venue, symbol, rate, reference_kind, reference_ms in (
        ("bitget", "BTCUSDT", "0.00005", "next_rate_update", now + 5 * 3_600_000),
        ("mexc", "BTC_USDT", "-0.00002", "next_settlement", now + 4 * 3_600_000),
    ):
        for index in range(8):
            funding_rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": now - (index + 1) * 4 * 3_600_000,
                "funding_rate": "0",
            })
        funding_rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "record_type": "current_estimate", "captured_at_ms": now,
            "funding_interval_hours": "4", "funding_rate": rate,
            "funding_time_reference_kind": reference_kind,
            "funding_time_reference_ms": reference_ms,
        })
    _write_funding(funding_path, funding_rows)
    research_path = tmp_path / "research.jsonl"
    current_spread = 100 * math.log(102.01 / 100.01)
    research_rows = [
        {
            "base_asset": "BTC", "observed_at_ms": now - (10 - index) * 60_000,
            "signed_spread_100_ln": str(current_spread + (index - 9) * 0.00001),
            "bitget_mid": str(100 * math.exp((current_spread + (index - 9) * 0.00001) / 100)),
            "mexc_mid": "100", "bitget_book_age_ms": 1000,
            "mexc_book_age_ms": 1200, "source_timestamp_skew_ms": 500,
            "quality_pass": True,
        }
        for index in range(10)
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
    assert authorization.frictions.execution_delay_cost_usdt > 0
    assert authorization.frictions.funding_cash_flow_usdt > 0
    assert authorization.frictions.deterministic_costs_usdt == (
        authorization.frictions.entry_fees_usdt
        + authorization.frictions.exit_fees_usdt
        + authorization.frictions.entry_slippage_usdt
        + authorization.frictions.exit_slippage_usdt
        + authorization.frictions.execution_delay_cost_usdt
    )
    assert diagnostic["deterministic_costs_usdt"]["gross_expenses_before_funding"] == str(
        authorization.frictions.deterministic_costs_usdt
    )
    assert diagnostic["deterministic_costs_usdt"]["signed_funding_cash_flow"] == str(
        authorization.frictions.funding_cash_flow_usdt
    )
    assert diagnostic["execution_delay_estimate"]["observation_count"] == 9
    assert diagnostic["execution_delay_estimate"]["authorization_gate_required"] is False
    assert diagnostic["funding_forecast"]["bitget"]["current_rate_applied"] is True
    assert diagnostic["funding_forecast"]["mexc"]["current_rate_applied"] is True
    assert diagnostic["funding_forecast"]["bitget"]["unpriced_settlement_count"] > 0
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


@pytest.mark.parametrize(
    ("bitget_rate", "mexc_rate", "expected_cash_flow"),
    [
        ("0.0001", "0.00005", D("0.005")),
        ("-0.0001", "0.00005", D("-0.015")),
    ],
)
def test_funding_forecast_preserves_positive_and_negative_cash_flows(
    bitget_rate, mexc_rate, expected_cash_flow,
):
    from exchange_convergence.portfolio_execution import _funding_forecast

    now = 1_700_000_000_000
    rows = []
    for venue, symbol, rate in (
        ("bitget", "BTCUSDT", bitget_rate),
        ("mexc", "BTC_USDT", mexc_rate),
    ):
        for index in range(8):
            rows.append({
                "base_asset": "BTC", "venue": venue, "symbol": symbol,
                "source": "public_historical_funding_endpoint",
                "settlement_timestamp_ms": now - (index + 1) * 8 * 3_600_000,
                "funding_rate": "0",
            })
        rows.append({
            "base_asset": "BTC", "venue": venue, "symbol": symbol,
            "record_type": "current_estimate", "captured_at_ms": now,
            "funding_interval_hours": "8", "funding_rate": rate,
            "funding_time_reference_kind": "next_settlement",
            "funding_time_reference_ms": now + 3_600_000,
        })
    cash_flow, details = _funding_forecast(
        rows,
        asset="BTC",
        bitget_symbol="BTCUSDT",
        mexc_symbol="BTC_USDT",
        rich_venue="bitget",
        notionals_by_venue_usdt={"bitget": D("100"), "mexc": D("100")},
        horizon_hours=24,
        now_ms=now,
    )
    assert cash_flow == expected_cash_flow
    assert details["bitget"]["priced_settlement_count"] == 1
    assert details["mexc"]["priced_settlement_count"] == 1
    assert details["bitget"]["unpriced_settlement_count"] == 2
    assert details["mexc"]["unpriced_settlement_count"] == 2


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
    assert plan.additional_costs_usdt == 0
    assert sum(plan.additional_costs_by_venue_usdt.values(), D("0")) == 0
    assert plan.mark_to_market_pnl_usdt is not None



@pytest.mark.parametrize(
    ("notional", "expected_margin", "expected_guard"),
    [
        ("20", "10", "-9"),
        ("100", "50", "-45"),
        ("400", "200", "-180"),
    ],
)
def test_only_per_leg_90_percent_margin_stop_scales_with_actual_entry_margin(
    notional, expected_margin, expected_guard
):
    margin_used, guard = _margin_loss_guard_for_notional(D(notional), D("90"))
    assert margin_used == D(expected_margin)
    assert guard == D(expected_guard)


def _funding_rows_for_exit(now, entry_time):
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
    return rows


def _build_margin_guard_exit_plan(
    tmp_path, *, rich_exit_price, cheap_exit_price, entry_delay=D("0"),
    notional=D("100"), maximum_holding_hours=24,
):
    now = 1_700_000_000_000
    depth = _write_common_inputs(tmp_path, now)
    snapshot_path = depth / "depth_snapshots.jsonl"
    snapshots = [json.loads(line) for line in snapshot_path.read_text().splitlines()]
    for snapshot in snapshots:
        if snapshot["exchange"] == "bitget":
            snapshot["bids"] = [[str(rich_exit_price - D("0.02")), "10", "10"]]
            snapshot["asks"] = [[str(rich_exit_price), "10", "10"]]
        else:
            snapshot["bids"] = [[str(cheap_exit_price), "10", "10"]]
            snapshot["asks"] = [[str(cheap_exit_price + D("0.02")), "10", "10"]]
    snapshot_path.write_text(
        "".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8"
    )
    entry_time = now - 5 * 3_600_000
    funding_path = tmp_path / "funding.jsonl"
    _write_funding(funding_path, _funding_rows_for_exit(now, entry_time))
    rich_entry = BookFill(
        OrderSide.SELL, notional / D("102"), notional, D("102"), D("102")
    )
    cheap_entry = BookFill(
        OrderSide.BUY, notional / D("100"), notional, D("100"), D("100")
    )
    position = PaperPosition(
        position_id="paper-margin-guard", symbol="BTC", rich_venue="bitget",
        entry_timestamp_ms=entry_time, authorization=None,
        rich_entry_fill=rich_entry, cheap_entry_fill=cheap_entry,
        entry_fees_usdt=D("0.02"),
        entry_execution_delay_cost_usdt=entry_delay,
    )
    return build_exit_plan(
        position=position, depth_dir=depth,
        funding_observations_path=funding_path, now_ms=now,
        convergence_exit_fraction=D("0"),
        maximum_holding_hours=maximum_holding_hours,
    )


def test_old_pair_loss_and_spread_expansion_stops_are_removed(tmp_path):
    plan = _build_margin_guard_exit_plan(
        tmp_path, rich_exit_price=D("112.2"), cheap_exit_price=D("90"),
        entry_delay=D("1"), maximum_holding_hours=1,
    )
    assert plan.net_mark_to_market_pnl_usdt < D("-20")
    assert plan.rich_leg_net_mark_to_market_pnl_usdt > plan.rich_leg_stop_loss_trigger_usdt
    assert plan.cheap_leg_net_mark_to_market_pnl_usdt > plan.cheap_leg_stop_loss_trigger_usdt
    # This fixture also widens the spread substantially and is older than its
    # configured remaining-value horizon; neither is a stop-loss trigger.
    assert plan.should_exit is False
    assert plan.reason == "hold_open_position"


def test_one_leg_drawdown_below_90_percent_does_not_stop_a_hedged_pair(tmp_path):
    plan = _build_margin_guard_exit_plan(
        tmp_path, rich_exit_price=D("113.2"), cheap_exit_price=D("112"),
        entry_delay=D("0.25"),
    )
    assert plan.rich_leg_mark_to_market_pnl_usdt < D("-10")
    assert plan.cheap_leg_mark_to_market_pnl_usdt > D("10")
    assert plan.rich_leg_net_mark_to_market_pnl_usdt > plan.rich_leg_stop_loss_trigger_usdt
    assert plan.cheap_leg_net_mark_to_market_pnl_usdt > plan.cheap_leg_stop_loss_trigger_usdt
    assert plan.per_leg_stop_loss_limit_pct == D("90")
    assert plan.should_exit is False
    assert plan.reason == "hold_open_position"


def test_either_leg_at_90_percent_margin_loss_closes_the_entire_pair(tmp_path):
    plan = _build_margin_guard_exit_plan(
        tmp_path, rich_exit_price=D("160"), cheap_exit_price=D("155"),
    )
    assert plan.rich_leg_net_mark_to_market_pnl_usdt <= plan.rich_leg_stop_loss_trigger_usdt
    assert plan.cheap_leg_net_mark_to_market_pnl_usdt > plan.cheap_leg_stop_loss_trigger_usdt
    assert plan.per_leg_stop_loss_limit_pct == D("90")
    assert plan.net_mark_to_market_pnl_usdt > D("-45")
    assert plan.should_exit
    assert "rich_leg_90_percent_margin_loss_stop" in plan.reason
    assert "cheap_leg_90_percent_margin_loss_stop" not in plan.reason


def test_p95_execution_delay_estimate_is_non_blocking_without_30_observations():
    from exchange_convergence.portfolio_execution import _execution_delay_cost

    now = 1_700_000_000_000
    rows = []
    for index, (bitget_mid, mexc_mid, spread) in enumerate((
        ("102", "100", "2"),
        ("102.1", "100", "2.1"),
        ("102.2", "100.1", "2.0"),
    )):
        rows.append({
            "base_asset": "BTC",
            "observed_at_ms": now + index * 60_000,
            "signed_spread_100_ln": spread,
            "bitget_mid": bitget_mid,
            "mexc_mid": mexc_mid,
            "quality_pass": True,
        })
    cost, details = _execution_delay_cost(
        rows, asset="BTC", notional_usdt=D("100")
    )
    assert details["observation_count"] == 2
    assert details["authorization_gate_required"] is False
    assert details["estimate_status"] == "estimated_from_available_sample"
    assert cost > 0

    unavailable_cost, unavailable = _execution_delay_cost(
        [], asset="BTC", notional_usdt=D("100")
    )
    assert unavailable_cost == 0
    assert unavailable["estimate_status"] == "unavailable_no_synchronized_observations"
    assert unavailable["cost_included_in_profitability"] is False
    assert unavailable["authorization_gate_required"] is False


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
