from decimal import Decimal as D

import pytest

from exchange_convergence.execution import BookFill, build_marketable_pair_entry
from exchange_convergence.models import BookLevel, Exchange, OrderBook, OrderSide
from exchange_convergence.profitability import (
    AuthorizedPairEntry,
    ConvergenceForecast,
    ForecastValidationEvidence,
    ForecastScenario,
    FillCostInput,
    authorize_pair_entry,
    TradeFriction,
    build_trade_friction,
    evaluate_profitability,
    execution_shortfall_vs_mid,
    require_profitable_trade,
    require_profitable_pair_trade,
)


def make_fill(side: OrderSide, *, qty: str, price: str) -> BookFill:
    quantity = D(qty)
    average = D(price)
    return BookFill(
        side=side,
        quantity_base=quantity,
        notional_usdt=quantity * average,
        average_price=average,
        top_of_book_price=average,
    )


def make_friction(**overrides: D) -> TradeFriction:
    values = {
        "entry_fees_usdt": D("1"),
        "exit_fees_usdt": D("1"),
        "entry_slippage_usdt": D("1"),
        "exit_slippage_usdt": D("1"),
        "funding_cash_flow_usdt": D("-1"),
        "transfer_fees_usdt": D("1"),
        "capital_opportunity_cost_usdt": D("1"),
        "execution_delay_cost_usdt": D("0"),
        "capital_lockup_cost_usdt": D("0"),
        "cancel_replace_costs_usdt": D("0"),
        "legging_risk_reserve_usdt": D("1"),
        "emergency_exit_reserve_usdt": D("1"),
        "model_uncertainty_reserve_usdt": D("1"),
        "other_costs_usdt": D("1"),
    }
    values.update(overrides)
    return TradeFriction(**values)


def validation_evidence(holdout_id: str, count: int) -> ForecastValidationEvidence:
    return ForecastValidationEvidence(
        holdout_id=holdout_id,
        report_sha256="a" * 64,
        training_data_end_ms=1_000,
        holdout_start_ms=1_001,
        holdout_end_ms=2_000,
        validated_at_ms=2_001,
        holdout_observation_count=count,
        probability_calibration_error=D("0.05"),
        maximum_calibration_error=D("0.10"),
    )


def test_buy_and_sell_execution_shortfall_is_measured_against_mid() -> None:
    buy = make_fill(OrderSide.BUY, qty="2", price="101")
    sell = make_fill(OrderSide.SELL, qty="2", price="99")
    assert execution_shortfall_vs_mid(buy, D("100")) == D("2")
    assert execution_shortfall_vs_mid(sell, D("100")) == D("2")


def test_price_improvement_is_not_used_to_offset_other_friction() -> None:
    improved_buy = make_fill(OrderSide.BUY, qty="1", price="99")
    assert execution_shortfall_vs_mid(improved_buy, D("100")) == D("0")


def test_friction_builder_counts_two_legs_at_entry_and_exit() -> None:
    entry = (
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="99"), D("100"), D("0.001")),
        FillCostInput(make_fill(OrderSide.BUY, qty="1", price="101"), D("100"), D("0.001")),
    )
    exit_fills = (
        FillCostInput(make_fill(OrderSide.BUY, qty="1", price="100"), D("99"), D("0.001")),
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="100"), D("101"), D("0.001")),
    )
    friction = build_trade_friction(
        entry_fills=entry,
        exit_fills=exit_fills,
        funding_cash_flow_usdt=D("-0.5"),
        transfer_fees_usdt=D("0.2"),
        capital_opportunity_cost_usdt=D("0.1"),
        execution_delay_cost_usdt=D("0"),
        capital_lockup_cost_usdt=D("0"),
        cancel_replace_costs_usdt=D("0"),
        legging_risk_reserve_usdt=D("0.3"),
        emergency_exit_reserve_usdt=D("0.4"),
        model_uncertainty_reserve_usdt=D("0.5"),
        other_costs_usdt=D("0.6"),
    )
    assert friction.entry_fees_usdt == D("0.200")
    assert friction.exit_fees_usdt == D("0.200")
    assert friction.entry_slippage_usdt == D("2")
    assert friction.exit_slippage_usdt == D("2")
    assert friction.funding_cash_flow_usdt == D("-0.5")
    assert friction.net_frictions_usdt == D("7.0")


def test_profitability_gate_approves_only_after_all_costs_are_covered() -> None:
    friction = make_friction()
    decision = evaluate_profitability(
        expected_gross_pnl_usdt=D("12"),
        frictions=friction,
        minimum_net_profit_usdt=D("1"),
    )
    assert friction.net_frictions_usdt == D("11")
    assert decision.expected_net_pnl_usdt == D("1")
    assert decision.approved is False  # Equality does not clear the hurdle.


def test_profitability_gate_rejects_gross_profit_below_cumulative_costs() -> None:
    decision = evaluate_profitability(
        expected_gross_pnl_usdt=D("10.99"),
        frictions=make_friction(),
        minimum_net_profit_usdt=D("0"),
    )
    assert decision.approved is False
    assert "does not cover cumulative" in decision.reason


def test_profitability_gate_accepts_only_positive_net_after_hurdle() -> None:
    decision = evaluate_profitability(
        expected_gross_pnl_usdt=D("12.01"),
        frictions=make_friction(),
        minimum_net_profit_usdt=D("1"),
    )
    assert decision.approved is True
    assert decision.expected_net_pnl_usdt == D("1.01")


def test_positive_funding_cash_flow_reduces_total_friction() -> None:
    friction = make_friction(funding_cash_flow_usdt=D("2"))
    assert friction.net_frictions_usdt == D("8")


def test_require_profitable_trade_fails_closed() -> None:
    with pytest.raises(ValueError, match="blocked"):
        require_profitable_trade(
            expected_gross_pnl_usdt=D("5"),
            frictions=make_friction(),
            minimum_net_profit_usdt=D("0"),
        )


def test_friction_builder_requires_both_legs_on_both_sides() -> None:
    with pytest.raises(ValueError, match="exactly two"):
        build_trade_friction(
            entry_fills=(),
            exit_fills=(),
            funding_cash_flow_usdt=D("0"),
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=D("0"),
            capital_lockup_cost_usdt=D("0"),
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=D("0"),
            emergency_exit_reserve_usdt=D("0"),
            model_uncertainty_reserve_usdt=D("0"),
            other_costs_usdt=D("0"),
        )


def test_negative_friction_component_is_rejected() -> None:
    with pytest.raises(ValueError, match="entry_fees_usdt"):
        make_friction(entry_fees_usdt=D("-0.01"))



def make_execution_book(
    exchange: Exchange, *, source_ts: int, received_ts: int
) -> OrderBook:
    return OrderBook(
        exchange=exchange,
        symbol="BTCUSDT" if exchange is Exchange.BITGET else "BTC_USDT",
        exchange_timestamp_ms=source_ts,
        received_timestamp_ms=received_ts,
        bids=(BookLevel(D("99"), D("10")),),
        asks=(BookLevel(D("101"), D("10")),),
    )


def test_pair_profitability_gate_requires_fresh_synchronized_books() -> None:
    decision = require_profitable_pair_trade(
        bitget_book=make_execution_book(
            Exchange.BITGET, source_ts=99_900, received_ts=99_950
        ),
        mexc_book=make_execution_book(
            Exchange.MEXC, source_ts=99_900, received_ts=99_950
        ),
        now_ms=100_000,
        bitget_clock_offset_ms=0,
        mexc_clock_offset_ms=0,
        expected_gross_pnl_usdt=D("12.01"),
        frictions=make_friction(),
        minimum_net_profit_usdt=D("1"),
    )
    assert decision.approved is True


def test_pair_profitability_gate_rejects_stale_receipt() -> None:
    with pytest.raises(ValueError, match="receipt age"):
        require_profitable_pair_trade(
            bitget_book=make_execution_book(
                Exchange.BITGET, source_ts=79_950, received_ts=80_000
            ),
            mexc_book=make_execution_book(
                Exchange.MEXC, source_ts=99_900, received_ts=99_950
            ),
            now_ms=100_000,
            bitget_clock_offset_ms=0,
            mexc_clock_offset_ms=0,
            expected_gross_pnl_usdt=D("100"),
            frictions=make_friction(),
            minimum_net_profit_usdt=D("0"),
        )


def test_pair_profitability_gate_includes_clock_calibration_uncertainty() -> None:
    with pytest.raises(ValueError, match="timestamp skew plus calibration uncertainty"):
        require_profitable_pair_trade(
            bitget_book=make_execution_book(
                Exchange.BITGET, source_ts=95_000, received_ts=99_950
            ),
            mexc_book=make_execution_book(
                Exchange.MEXC, source_ts=100_000, received_ts=99_950
            ),
            now_ms=100_000,
            bitget_clock_offset_ms=0,
            mexc_clock_offset_ms=0,
            bitget_clock_uncertainty_ms=3_000,
            mexc_clock_uncertainty_ms=3_000,
            expected_gross_pnl_usdt=D("100"),
            frictions=make_friction(),
            minimum_net_profit_usdt=D("0"),
        )


def test_pair_profitability_gate_rejects_excessive_corrected_source_skew() -> None:
    with pytest.raises(ValueError, match="timestamp skew"):
        require_profitable_pair_trade(
            bitget_book=make_execution_book(
                Exchange.BITGET, source_ts=90_000, received_ts=99_950
            ),
            mexc_book=make_execution_book(
                Exchange.MEXC, source_ts=101_000, received_ts=101_050
            ),
            now_ms=101_100,
            bitget_clock_offset_ms=0,
            mexc_clock_offset_ms=0,
            expected_gross_pnl_usdt=D("100"),
            frictions=make_friction(),
            minimum_net_profit_usdt=D("0"),
        )



def test_friction_builder_rejects_exit_quantity_mismatch() -> None:
    entry = (
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="99"), D("100"), D("0.001")),
        FillCostInput(make_fill(OrderSide.BUY, qty="1", price="101"), D("100"), D("0.001")),
    )
    mismatched_exit = (
        FillCostInput(make_fill(OrderSide.BUY, qty="0.9", price="100"), D("99"), D("0.001")),
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="100"), D("101"), D("0.001")),
    )
    with pytest.raises(ValueError, match="base quantities must match"):
        build_trade_friction(
            entry_fills=entry,
            exit_fills=mismatched_exit,
            funding_cash_flow_usdt=D("0"),
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=D("0"),
            capital_lockup_cost_usdt=D("0"),
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=D("0"),
            emergency_exit_reserve_usdt=D("0"),
            model_uncertainty_reserve_usdt=D("0"),
            other_costs_usdt=D("0"),
        )



def make_forecast(expected_gross: D) -> ConvergenceForecast:
    return ConvergenceForecast(
        horizon="24h",
        model_id="test-model-v1",
        holdout_id="test-holdout-2026-01",
        out_of_sample_validated=True,
        calibration_observation_count=100,
        validation_evidence=validation_evidence("test-holdout-2026-01", 100),
        scenarios=(
            ForecastScenario(
                "partial-convergence", D("0.5"), expected_gross * D("2") + D("20")
            ),
            ForecastScenario("adverse-divergence", D("0.5"), D("-20")),
        ),
    )


def test_authorized_pair_entry_requires_and_returns_net_profit_approval() -> None:
    bitget = make_execution_book(
        Exchange.BITGET, source_ts=99_900, received_ts=99_950
    )
    mexc = make_execution_book(
        Exchange.MEXC, source_ts=99_900, received_ts=99_950
    )
    pair = build_marketable_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=D("500"),
    )
    entry_costs = (
        FillCostInput(pair.rich_fill, bitget.mid_price, D("0.001")),
        FillCostInput(pair.cheap_fill, mexc.mid_price, D("0.001")),
    )
    exit_costs = (
        FillCostInput(
            make_fill(OrderSide.BUY, qty=str(pair.rich_fill.quantity_base), price="101"),
            D("100"),
            D("0.001"),
        ),
        FillCostInput(
            make_fill(OrderSide.SELL, qty=str(pair.cheap_fill.quantity_base), price="99"),
            D("100"),
            D("0.001"),
        ),
    )
    authorized = authorize_pair_entry(
        pair_entry=pair,
        bitget_book=bitget,
        mexc_book=mexc,
        entry_fills=entry_costs,
        exit_fills=exit_costs,
        funding_cash_flow_usdt=D("0"),
        transfer_fees_usdt=D("0"),
        capital_opportunity_cost_usdt=D("0"),
        execution_delay_cost_usdt=D("0"),
        capital_lockup_cost_usdt=D("0"),
        cancel_replace_costs_usdt=D("0"),
        legging_risk_reserve_usdt=D("0"),
        emergency_exit_reserve_usdt=D("0"),
        model_uncertainty_reserve_usdt=D("0"),
        other_costs_usdt=D("0"),
        now_ms=100_000,
        bitget_clock_offset_ms=0,
        mexc_clock_offset_ms=0,
        forecast=make_forecast(D("100")),
        minimum_net_profit_usdt=D("1"),
    )
    assert isinstance(authorized, AuthorizedPairEntry)
    assert authorized.decision.approved is True
    assert authorized.decision.expected_net_pnl_usdt > D("1")


def test_authorized_pair_entry_rejects_insufficient_expected_profit() -> None:
    bitget = make_execution_book(
        Exchange.BITGET, source_ts=99_900, received_ts=99_950
    )
    mexc = make_execution_book(
        Exchange.MEXC, source_ts=99_900, received_ts=99_950
    )
    pair = build_marketable_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=D("500"),
    )
    entry_costs = (
        FillCostInput(pair.rich_fill, bitget.mid_price, D("0.001")),
        FillCostInput(pair.cheap_fill, mexc.mid_price, D("0.001")),
    )
    exit_costs = (
        FillCostInput(
            make_fill(OrderSide.BUY, qty=str(pair.rich_fill.quantity_base), price="101"),
            D("100"),
            D("0.001"),
        ),
        FillCostInput(
            make_fill(OrderSide.SELL, qty=str(pair.cheap_fill.quantity_base), price="99"),
            D("100"),
            D("0.001"),
        ),
    )
    with pytest.raises(ValueError, match="does not cover cumulative") as rejected:
        authorize_pair_entry(
            pair_entry=pair,
            bitget_book=bitget,
            mexc_book=mexc,
            entry_fills=entry_costs,
            exit_fills=exit_costs,
            funding_cash_flow_usdt=D("0"),
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=D("0"),
            capital_lockup_cost_usdt=D("0"),
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=D("0"),
            emergency_exit_reserve_usdt=D("0"),
            model_uncertainty_reserve_usdt=D("0"),
            other_costs_usdt=D("0"),
            now_ms=100_000,
            bitget_clock_offset_ms=0,
            mexc_clock_offset_ms=0,
            forecast=make_forecast(D("10")),
            minimum_net_profit_usdt=D("0"),
        )
    assert "expected_gross_pnl_usdt=" in str(rejected.value)
    assert "net_frictions_usdt=" in str(rejected.value)
    assert "expected_net_pnl_usdt=" in str(rejected.value)



def test_friction_builder_rejects_exit_side_that_does_not_close_position() -> None:
    entry = (
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="99"), D("100"), D("0.001")),
        FillCostInput(make_fill(OrderSide.BUY, qty="1", price="101"), D("100"), D("0.001")),
    )
    wrong_side_exit = (
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="100"), D("100"), D("0.001")),
        FillCostInput(make_fill(OrderSide.SELL, qty="1", price="100"), D("100"), D("0.001")),
    )
    with pytest.raises(ValueError, match="exit side must reverse"):
        build_trade_friction(
            entry_fills=entry,
            exit_fills=wrong_side_exit,
            funding_cash_flow_usdt=D("0"),
            transfer_fees_usdt=D("0"),
            capital_opportunity_cost_usdt=D("0"),
            execution_delay_cost_usdt=D("0"),
            capital_lockup_cost_usdt=D("0"),
            cancel_replace_costs_usdt=D("0"),
            legging_risk_reserve_usdt=D("0"),
            emergency_exit_reserve_usdt=D("0"),
            model_uncertainty_reserve_usdt=D("0"),
            other_costs_usdt=D("0"),
        )



def test_delay_capital_lockup_and_cancel_replace_are_counted() -> None:
    friction = make_friction(
        execution_delay_cost_usdt=D("1"),
        capital_lockup_cost_usdt=D("2"),
        cancel_replace_costs_usdt=D("3"),
    )
    assert friction.net_frictions_usdt == D("17")



def test_forecast_uses_probability_weighted_convergence_and_adverse_scenarios() -> None:
    forecast = ConvergenceForecast(
        horizon="12h",
        model_id="validated-model-v2",
        holdout_id="holdout-2026-Q3",
        out_of_sample_validated=True,
        calibration_observation_count=250,
        validation_evidence=validation_evidence("holdout-2026-Q3", 250),
        scenarios=(
            ForecastScenario("partial-convergence", D("0.75"), D("100")),
            ForecastScenario("adverse-divergence", D("0.25"), D("-20")),
        ),
    )
    assert forecast.expected_gross_pnl_usdt == D("70.00")


def test_uncalibrated_forecast_cannot_authorize_trades() -> None:
    with pytest.raises(ValueError, match="uncalibrated or unvalidated"):
        ConvergenceForecast(
            horizon="24h",
            model_id="draft-model",
            holdout_id="not-validated",
            out_of_sample_validated=False,
            calibration_observation_count=100,
            validation_evidence=validation_evidence("not-validated", 100),
            scenarios=(
                ForecastScenario("convergence", D("0.5"), D("100")),
                ForecastScenario("adverse", D("0.5"), D("-50")),
            ),
        )


def test_forecast_rejects_probabilities_that_do_not_sum_to_one() -> None:
    with pytest.raises(ValueError, match="probabilities must sum to one"):
        ConvergenceForecast(
            horizon="24h",
            model_id="validated-model",
            holdout_id="holdout-1",
            out_of_sample_validated=True,
            calibration_observation_count=100,
            validation_evidence=validation_evidence("holdout-1", 100),
            scenarios=(
                ForecastScenario("convergence", D("0.6"), D("100")),
                ForecastScenario("adverse", D("0.3"), D("-50")),
            ),
        )



def test_forecast_rejects_missing_adverse_loss_scenario() -> None:
    with pytest.raises(ValueError, match="adverse-loss outcome"):
        ConvergenceForecast(
            horizon="24h",
            model_id="validated-model",
            holdout_id="holdout-1",
            out_of_sample_validated=True,
            calibration_observation_count=100,
            validation_evidence=validation_evidence("holdout-1", 100),
            scenarios=(
                ForecastScenario("partial-convergence", D("0.5"), D("100")),
                ForecastScenario("flat", D("0.5"), D("0")),
            ),
        )

def test_validation_evidence_rejects_holdout_overlap() -> None:
    with pytest.raises(ValueError, match="strictly after"):
        ForecastValidationEvidence(
            holdout_id="holdout",
            report_sha256="c" * 64,
            training_data_end_ms=2_000,
            holdout_start_ms=2_000,
            holdout_end_ms=3_000,
            validated_at_ms=3_001,
            holdout_observation_count=100,
            probability_calibration_error=D("0.05"),
            maximum_calibration_error=D("0.10"),
        )


def test_validation_evidence_rejects_calibration_error_above_limit() -> None:
    with pytest.raises(ValueError, match="exceeds its allowed maximum"):
        ForecastValidationEvidence(
            holdout_id="holdout",
            report_sha256="c" * 64,
            training_data_end_ms=1_000,
            holdout_start_ms=1_001,
            holdout_end_ms=2_000,
            validated_at_ms=2_001,
            holdout_observation_count=100,
            probability_calibration_error=D("0.15"),
            maximum_calibration_error=D("0.10"),
        )


def test_validation_evidence_rejects_invalid_report_digest() -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        ForecastValidationEvidence(
            holdout_id="holdout",
            report_sha256="not-a-digest",
            training_data_end_ms=1_000,
            holdout_start_ms=1_001,
            holdout_end_ms=2_000,
            validated_at_ms=2_001,
            holdout_observation_count=100,
            probability_calibration_error=D("0.05"),
            maximum_calibration_error=D("0.10"),
        )
