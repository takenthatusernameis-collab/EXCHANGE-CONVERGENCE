from decimal import Decimal as D

import pytest

from exchange_convergence.execution import BookFill, build_marketable_pair_entry
from exchange_convergence.models import BookLevel, Exchange, OrderBook, OrderSide
from exchange_convergence.paper import PaperLedger
from exchange_convergence.profitability import (
    ConvergenceForecast,
    ForecastValidationEvidence,
    ForecastScenario,
    FillCostInput,
    authorize_pair_entry,
)


def validation_evidence() -> ForecastValidationEvidence:
    return ForecastValidationEvidence(
        holdout_id="independent-holdout",
        report_sha256="b" * 64,
        training_data_end_ms=1_000,
        holdout_start_ms=1_001,
        holdout_end_ms=2_000,
        validated_at_ms=2_001,
        holdout_observation_count=100,
        probability_calibration_error=D("0.05"),
        maximum_calibration_error=D("0.10"),
    )


def book(exchange: Exchange) -> OrderBook:
    return OrderBook(
        exchange=exchange,
        symbol="BTCUSDT" if exchange is Exchange.BITGET else "BTC_USDT",
        exchange_timestamp_ms=99_900,
        received_timestamp_ms=99_950,
        bids=(BookLevel(D("99"), D("20")),),
        asks=(BookLevel(D("101"), D("20")),),
    )


def make_authorization():
    bitget, mexc = book(Exchange.BITGET), book(Exchange.MEXC)
    pair = build_marketable_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=D("500"),
    )
    entry = (
        FillCostInput(pair.rich_fill, bitget.mid_price, D("0.001")),
        FillCostInput(pair.cheap_fill, mexc.mid_price, D("0.001")),
    )
    exit_fills = (
        FillCostInput(
            BookFill(OrderSide.BUY, pair.rich_fill.quantity_base, pair.rich_fill.quantity_base * D("101"), D("101"), D("101")),
            D("100"), D("0.001"),
        ),
        FillCostInput(
            BookFill(OrderSide.SELL, pair.cheap_fill.quantity_base, pair.cheap_fill.quantity_base * D("99"), D("99"), D("99")),
            D("100"), D("0.001"),
        ),
    )
    forecast = ConvergenceForecast(
        horizon="24h",
        model_id="validated-model",
        holdout_id="independent-holdout",
        out_of_sample_validated=True,
        calibration_observation_count=100,
        validation_evidence=validation_evidence(),
        scenarios=(
            ForecastScenario("convergence", D("0.9"), D("100")),
            ForecastScenario("adverse", D("0.1"), D("-20")),
        ),
    )
    return authorize_pair_entry(
        pair_entry=pair,
        bitget_book=bitget,
        mexc_book=mexc,
        entry_fills=entry,
        exit_fills=exit_fills,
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
        forecast=forecast,
        minimum_net_profit_usdt=D("1"),
    )


def test_ledger_books_only_authorized_pair_entry_and_persists_audit(tmp_path):
    path = tmp_path / "paper-ledger.jsonl"
    ledger = PaperLedger(path)
    position = ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=make_authorization(),
    )
    assert position.position_id == "paper-001"
    assert len(ledger.open_positions) == 1
    content = path.read_text()
    assert '"expected_net_pnl_usdt"' in content
    assert '"model_id":"validated-model"' in content
    assert '"net_frictions"' in content
    assert '"validation_evidence"' in content
    assert '"report_sha256"' in content


def test_ledger_rejects_raw_pair_entry(tmp_path):
    ledger = PaperLedger(tmp_path / "paper-ledger.jsonl")
    pair = build_marketable_pair_entry(
        rich_venue="bitget",
        bitget_book=book(Exchange.BITGET),
        mexc_book=book(Exchange.MEXC),
        target_notional_per_leg_usdt=D("500"),
    )
    with pytest.raises(TypeError, match="AuthorizedPairEntry"):
        ledger.book_entry(
            position_id="raw",
            symbol="BTC/USDT",
            entry_timestamp_ms=100_000,
            authorization=pair,
        )


def test_ledger_prevents_second_open_spread(tmp_path):
    ledger = PaperLedger(tmp_path / "paper-ledger.jsonl")
    auth = make_authorization()
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    with pytest.raises(ValueError, match="only one underlying"):
        ledger.book_entry(
            position_id="paper-002",
            symbol="ETH/USDT",
            entry_timestamp_ms=100_001,
            authorization=auth,
        )


def test_ledger_reloads_persisted_open_position(tmp_path):
    path = tmp_path / "paper-ledger.jsonl"
    PaperLedger(path).book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=make_authorization(),
    )
    restored = PaperLedger(path)
    assert len(restored.open_positions) == 1
    assert restored.open_positions[0].position_id == "paper-001"


def test_ledger_rejects_duplicate_position_id(tmp_path):
    ledger = PaperLedger(tmp_path / "paper-ledger.jsonl")
    auth = make_authorization()
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    with pytest.raises(ValueError, match="duplicate"):
        ledger.book_entry(
            position_id="paper-001",
            symbol="BTC/USDT",
            entry_timestamp_ms=100_001,
            authorization=auth,
        )
