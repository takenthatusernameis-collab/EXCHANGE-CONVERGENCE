from decimal import Decimal as D
import inspect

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


def _funded_ledger(path):
    return PaperLedger(
        path,
        initial_balance_per_venue_usdt=D("300"),
        margin_per_venue_usdt=D("250"),
    )


def make_authorization(target_notional=D("500")):
    bitget, mexc = book(Exchange.BITGET), book(Exchange.MEXC)
    pair = build_marketable_pair_entry(
        rich_venue="bitget",
        bitget_book=bitget,
        mexc_book=mexc,
        target_notional_per_leg_usdt=target_notional,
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
    ledger = _funded_ledger(path)
    position = ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=make_authorization(),
    )
    assert position.position_id == "paper-001"
    assert len(ledger.open_positions) == 1
    assert ledger.reserved_margin_by_venue_usdt == {"bitget": D("250"), "mexc": D("250")}
    assert ledger.available_margin_by_venue_usdt == {"bitget": D("49.5"), "mexc": D("49.5")}
    content = path.read_text()
    assert '"expected_net_pnl_usdt"' in content
    assert '"model_id":"validated-model"' in content
    assert '"net_frictions"' in content
    assert '"validation_evidence"' in content
    assert '"report_sha256"' in content


def test_ledger_rejects_raw_pair_entry(tmp_path):
    ledger = _funded_ledger(tmp_path / "paper-ledger.jsonl")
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
    ledger = _funded_ledger(tmp_path / "paper-ledger.jsonl")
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
    _funded_ledger(path).book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=make_authorization(),
    )
    restored = _funded_ledger(path)
    assert len(restored.open_positions) == 1
    assert restored.open_positions[0].position_id == "paper-001"


def test_ledger_rejects_duplicate_position_id(tmp_path):
    ledger = _funded_ledger(tmp_path / "paper-ledger.jsonl")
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



def make_exit_inputs(auth):
    rich = auth.pair_entry.rich_fill
    cheap = auth.pair_entry.cheap_fill
    rich_exit = BookFill(
        OrderSide.BUY,
        rich.quantity_base,
        rich.quantity_base * D("101"),
        D("101"),
        D("101"),
    )
    cheap_exit = BookFill(
        OrderSide.SELL,
        cheap.quantity_base,
        cheap.quantity_base * D("99"),
        D("99"),
        D("99"),
    )
    return (
        FillCostInput(rich_exit, D("100"), D("0.001")),
        FillCostInput(cheap_exit, D("100"), D("0.001")),
    )


def book_exit(ledger, position_id, *, rich_exit=None, cheap_exit=None):
    if rich_exit is None or cheap_exit is None:
        defaults = make_exit_inputs(make_authorization())
        rich_exit = rich_exit or defaults[0]
        cheap_exit = cheap_exit or defaults[1]
    return ledger.book_exit(
        position_id=position_id,
        exit_timestamp_ms=101_000,
        bitget_book=book(Exchange.BITGET),
        mexc_book=book(Exchange.MEXC),
        bitget_clock_offset_ms=0,
        mexc_clock_offset_ms=0,
        rich_exit=rich_exit,
        cheap_exit=cheap_exit,
        now_ms=101_000,
        funding_cash_flow_usdt=D("2"),
        additional_costs_usdt=D("0.50"),
        funding_cash_flow_by_venue_usdt={"bitget": D("2"), "mexc": D("0")},
        additional_costs_by_venue_usdt={"bitget": D("0.25"), "mexc": D("0.25")},
    )


def test_ledger_requires_explicit_funding_and_additional_cost_inputs():
    parameters = inspect.signature(PaperLedger.book_exit).parameters
    assert parameters["funding_cash_flow_usdt"].default is inspect.Parameter.empty
    assert parameters["additional_costs_usdt"].default is inspect.Parameter.empty


def test_ledger_closes_full_position_and_persists_realized_pnl(tmp_path):
    path = tmp_path / "paper-ledger.jsonl"
    auth = make_authorization()
    ledger = _funded_ledger(path)
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )

    closed = book_exit(ledger, "paper-001", **dict(zip(("rich_exit", "cheap_exit"), make_exit_inputs(auth))))

    assert len(ledger.open_positions) == 0
    assert len(ledger.closed_positions) == 1
    assert closed.position_id == "paper-001"
    assert closed.realized_gross_pnl_usdt < D("0")
    assert closed.realized_net_pnl_usdt == (
        closed.realized_gross_pnl_usdt
        - closed.entry_fees_usdt
        - closed.exit_fees_usdt
        - closed.additional_costs_usdt
        + closed.funding_cash_flow_usdt
    )

    restored = PaperLedger(path)
    assert len(restored.open_positions) == 0
    assert len(restored.closed_positions) == 1
    assert restored.closed_positions[0].realized_net_pnl_usdt == closed.realized_net_pnl_usdt


def test_ledger_rejects_exit_with_mismatched_base_quantity(tmp_path):
    auth = make_authorization()
    ledger = _funded_ledger(tmp_path / "paper-ledger.jsonl")
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    rich_exit, cheap_exit = make_exit_inputs(auth)
    bad_qty = rich_exit.fill.quantity_base + D("0.01")
    bad_fill = BookFill(
        OrderSide.BUY,
        bad_qty,
        bad_qty * D("101"),
        D("101"),
        D("101"),
    )
    with pytest.raises(ValueError, match="quantity"):
        book_exit(
            ledger,
            "paper-001",
            rich_exit=FillCostInput(bad_fill, D("100"), D("0.001")),
            cheap_exit=cheap_exit,
        )
    assert len(ledger.open_positions) == 1


def test_ledger_rejects_exit_on_same_side_as_entry(tmp_path):
    auth = make_authorization()
    ledger = _funded_ledger(tmp_path / "paper-ledger.jsonl")
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    rich_exit, cheap_exit = make_exit_inputs(auth)
    wrong_side = BookFill(
        OrderSide.SELL,
        rich_exit.fill.quantity_base,
        rich_exit.fill.quantity_base * D("99"),
        D("99"),
        D("99"),
    )
    with pytest.raises(ValueError, match="side"):
        book_exit(
            ledger,
            "paper-001",
            rich_exit=FillCostInput(wrong_side, D("100"), D("0.001")),
            cheap_exit=cheap_exit,
        )
    assert len(ledger.open_positions) == 1


def test_ledger_rejects_duplicate_exit_and_allows_reopen_after_close(tmp_path):
    path = tmp_path / "paper-ledger.jsonl"
    auth = make_authorization()
    ledger = _funded_ledger(path)
    ledger.book_entry(
        position_id="paper-001",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    rich_exit, cheap_exit = make_exit_inputs(auth)
    book_exit(ledger, "paper-001", rich_exit=rich_exit, cheap_exit=cheap_exit)
    with pytest.raises(ValueError, match="already closed"):
        book_exit(ledger, "paper-001", rich_exit=rich_exit, cheap_exit=cheap_exit)

    ledger.book_entry(
        position_id="paper-002",
        symbol="ETH/USDT",
        entry_timestamp_ms=102_000,
        authorization=auth,
    )
    assert len(ledger.open_positions) == 1
    assert len(ledger.closed_positions) == 1
    restored = PaperLedger(path)
    assert len(restored.open_positions) == 1
    assert len(restored.closed_positions) == 1



def test_ledger_rejects_entry_when_margin_and_entry_fee_exceed_prefunded_balance(tmp_path):
    ledger = PaperLedger(
        tmp_path / "small-balance.jsonl",
        initial_balance_per_venue_usdt=D("5"),
        margin_per_venue_usdt=D("5"),
    )
    with pytest.raises(ValueError, match="insufficient_prefunded_bitget_margin_and_entry_fee"):
        ledger.book_entry(
            position_id="too-large",
            symbol="BTC/USDT",
            entry_timestamp_ms=100_000,
            authorization=make_authorization(target_notional=D("10")),
        )



def test_closed_pnl_is_reconciled_to_each_venue_balance(tmp_path):
    path = tmp_path / "venue-pnl.jsonl"
    ledger = _funded_ledger(path)
    auth = make_authorization()
    ledger.book_entry(
        position_id="venue-pnl",
        symbol="BTC/USDT",
        entry_timestamp_ms=100_000,
        authorization=auth,
    )
    closed = book_exit(ledger, "venue-pnl")
    after = ledger.venue_balances_usdt
    assert closed.venue_allocation_complete is True
    assert closed.bitget_realized_net_pnl_usdt + closed.mexc_realized_net_pnl_usdt == closed.realized_net_pnl_usdt
    assert after["bitget"] == D("300") + closed.bitget_realized_net_pnl_usdt
    assert after["mexc"] == D("300") + closed.mexc_realized_net_pnl_usdt
    assert abs(
        sum(after.values()) - D("600") - closed.realized_net_pnl_usdt
    ) < D("0.000000000000000000000001")
