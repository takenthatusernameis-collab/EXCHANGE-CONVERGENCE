from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from exchange_convergence.paper_cycle import run_cycle



def _screened_candidate(asset: str, *, spread: str = "0.5", timestamp_ms: int = 1_796_263_200_000):
    value = Decimal(spread)
    return {
        "base_asset": asset,
        "quality_pass": True,
        "observed_at_ms": timestamp_ms,
        "signed_spread_100_ln": str(value),
        "rich_venue": "bitget" if value > 0 else "mexc",
    }


def test_cycle_records_observation_but_never_authorizes_entry(tmp_path: Path) -> None:
    summary = tmp_path / "shadow_summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {"quality_pass_observations": 123},
        "unique_assets_with_quality_pass": 42,
        "diagnostic_ranked_candidates": [{"base_asset": "BTC"}],
        "activation_blockers": ["independent holdout not complete"],
        "strategy_entries_enabled": False,
    }), encoding="utf-8")
    report = run_cycle(
        observation_summary=summary,
        state_dir=tmp_path / "state",
        run_id="100",
        now=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    assert report["cycle"]["quality_pass_observations"] == 123
    assert report["cycle"]["diagnostic_candidate_count"] == 1
    assert report["cycle"]["paper_entry_authorized"] is False
    assert report["portfolio"]["initial_capital_usdt"] == 100.0
    assert report["portfolio"]["equity_usdt"] == 100.0
    assert report["portfolio"]["venue_cash_balances_usdt"] == {"bitget": "50", "mexc": "50"}
    assert report["portfolio"]["capital_contribution_this_cycle_usdt"] == 0.0
    assert report["portfolio"]["strategy_entries_enabled"] is True
    assert report["portfolio"]["strategy_entry_mode"] == "exploratory_execution_gated_paper_only"
    assert report["portfolio"]["paper_entry_authorized"] is False


def test_cycle_is_idempotent_for_workflow_rerun(tmp_path: Path) -> None:
    summary = tmp_path / "shadow_summary.json"
    summary.write_text(json.dumps({"input_present": True, "counts": {}}), encoding="utf-8")
    state = tmp_path / "state"
    kwargs = {
        "observation_summary": summary,
        "state_dir": state,
        "run_id": "101",
        "run_attempt": "1",
        "now": datetime(2026, 12, 1, tzinfo=timezone.utc),
    }
    run_cycle(**kwargs)
    run_cycle(**kwargs)
    lines = (state / "paper_cycle_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1


def test_missing_capture_fails_closed_and_preserves_equity(tmp_path: Path) -> None:
    state = tmp_path / "state"
    report = run_cycle(
        observation_summary=tmp_path / "missing.json",
        state_dir=state,
        run_id="102",
    )
    assert report["cycle"]["capture_input_present"] is False
    assert report["cycle"]["paper_entry_authorized"] is False
    assert report["portfolio"]["equity_usdt"] == 100.0
    assert "current paired capture input missing" in report["cycle"]["activation_blockers"]


def test_legacy_ten_usdt_no_trade_account_is_migrated_with_audited_contribution(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 10.0,
        "equity_usdt": 10.0,
        "realized_equity_usdt": 10.0,
        "realized_pnl_usdt": 0.0,
        "peak_equity_usdt": 10.0,
        "max_drawdown_pct": 0.0,
        "open_positions_count": 0,
        "open_positions": [],
        "cumulative_capital_contributions_usdt": 0.0,
    }), encoding="utf-8")
    (state / "paper_positions.jsonl").write_text("", encoding="utf-8")
    old_cycles = [
        {
            "cycle_id": f"legacy-{index}",
            "timestamp_utc": f"2026-12-01T10:0{index}:00+00:00",
            "decision": "NO_TRADE",
            "paper_positions_opened_this_cycle": 0,
            **({"paper_positions_closed_this_cycle": 0} if index else {}),
        }
        for index in range(2)
    ]
    (state / "paper_cycle_events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in old_cycles),
        encoding="utf-8",
    )
    old_points = [
        {
            "cycle_id": row["cycle_id"],
            "timestamp_utc": row["timestamp_utc"],
            "equity_usdt": 10.0,
            "realized_equity_usdt": 10.0,
            "realized_pnl_usdt": 0.0,
            "unrealized_pnl_usdt": 0.0,
            "peak_equity_usdt": 10.0,
            "drawdown_pct": 0.0,
            "open_positions_count": 0,
            "decision": "NO_TRADE",
            "mark_status": "realized_only_no_open_positions",
        }
        for row in old_cycles
    ]
    (state / "equity_curve.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in old_points),
        encoding="utf-8",
    )
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"input_present": False, "counts": {}}), encoding="utf-8")

    report = run_cycle(
        observation_summary=summary,
        state_dir=state,
        run_id="capital-migration",
        now=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )

    portfolio = report["portfolio"]
    assert portfolio["original_initial_capital_usdt"] == 10.0
    assert portfolio["initial_capital_usdt"] == 100.0
    assert portfolio["capital_contribution_this_cycle_usdt"] == 90.0
    assert portfolio["cumulative_capital_contributions_usdt"] == 90.0
    assert portfolio["venue_cash_balances_usdt"] == {"bitget": "50", "mexc": "50"}
    assert portfolio["equity_usdt"] == 100.0
    assert report["cycle"]["capital_contribution_usdt"] == 90.0
    assert report["cycle"]["capital_contribution_by_venue_usdt"] == {
        "bitget": 45.0, "mexc": 45.0,
    }
    curve = [
        json.loads(line)
        for line in (state / "equity_curve.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [point.get("capital_contribution_usdt", 0.0) for point in curve] == [0.0, 0.0, 90.0]
    assert "90.00 USDT" in (state / "equity_curve.md").read_text(encoding="utf-8")
    assert "Net trading P&L | 0.00 USDT" in (state / "equity_curve.md").read_text(encoding="utf-8")


def test_legacy_capital_migration_refuses_to_rebase_any_trade_history(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 10.0,
        "open_positions_count": 0,
        "open_positions": [],
    }), encoding="utf-8")
    (state / "paper_positions.jsonl").write_text("", encoding="utf-8")
    (state / "paper_cycle_events.jsonl").write_text(json.dumps({
        "cycle_id": "prior-trade",
        "paper_positions_opened_this_cycle": 1,
        "paper_positions_closed_this_cycle": 0,
    }) + "\n", encoding="utf-8")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"input_present": False, "counts": {}}), encoding="utf-8")

    import pytest
    with pytest.raises(ValueError, match="paper capital increase blocked"):
        run_cycle(
            observation_summary=summary,
            state_dir=state,
            run_id="unsafe-capital-migration",
            now=datetime(2026, 12, 2, tzinfo=timezone.utc),
        )



def _open_position():
    return SimpleNamespace(
        position_id="open-btc", symbol="BTC", rich_venue="bitget",
        entry_timestamp_ms=1_700_000_000_000,
    )


class _FakeLedger:
    def __init__(self, path, position):
        self.open = [position]
        self.closed = []
        self.entries = 0
        self.fail_entry = False

    @property
    def open_positions(self):
        return tuple(self.open)

    @property
    def closed_positions(self):
        return tuple(self.closed)

    def book_exit(self, **kwargs):
        self.open.clear()
        self.closed.append(SimpleNamespace(
            position_id=kwargs.get("position_id", "closed-position"),
            realized_net_pnl_usdt=Decimal("0.1"),
        ))

    def book_entry(self, **kwargs):
        if self.fail_entry:
            raise ValueError("insufficient_prefunded_venue_margin_after_exit")
        self.entries += 1
        self.open.append(_open_position())


def _exit_plan(*, should_exit, mtm=Decimal("-0.5"), switching=Decimal("0.5"), remaining=Decimal("24")):
    return SimpleNamespace(
        should_exit=should_exit,
        reason="test exit trigger" if should_exit else "hold_open_position",
        mark_to_market_pnl_usdt=mtm,
        net_mark_to_market_pnl_usdt=mtm,
        switching_cost_usdt=switching,
        remaining_horizon_hours=remaining,
        bitget_book=None,
        mexc_book=None,
        bitget_clock_offset_ms=0,
        mexc_clock_offset_ms=0,
        bitget_clock_uncertainty_ms=0,
        mexc_clock_uncertainty_ms=0,
        rich_exit=None,
        cheap_exit=None,
        funding_cash_flow_usdt=Decimal("0"),
        additional_costs_usdt=Decimal("0"),
        funding_cash_flow_by_venue_usdt={"bitget": Decimal("0"), "mexc": Decimal("0")},
        additional_costs_by_venue_usdt={"bitget": Decimal("0"), "mexc": Decimal("0")},
    )


def test_open_position_equity_is_marked_to_market_when_fresh_exit_evidence_exists(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 100.0, "open_positions_count": 1,
        "peak_equity_usdt": 100.0, "max_drawdown_pct": 0.0,
    }))
    (state / "paper_positions.jsonl").write_text("")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"input_present": True, "counts": {}}))
    ledger = _FakeLedger(tmp_path / "paper_positions.jsonl", _open_position())
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: _exit_plan(should_exit=False))
    report = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="mtm",
        depth_dir=tmp_path / "depth", funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["portfolio"]["unrealized_pnl_usdt"] == -0.5
    assert report["portfolio"]["equity_usdt"] == 99.5
    assert report["portfolio"]["max_drawdown_pct"] == 0.5
    assert report["portfolio"]["equity_status"].startswith("net_liquidation_marked")


def test_exit_trigger_allows_fresh_exploratory_alternative_after_closing_position(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 100.0, "open_positions_count": 1,
        "peak_equity_usdt": 100.0, "max_drawdown_pct": 0.0,
    }))
    (state / "paper_positions.jsonl").write_text("")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "diagnostic_ranked_candidates": [_screened_candidate("ALT", spread="-0.75")],
    }))
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True, "candidate_forecasts": {"ALT": {"holdout_validated": True}},
    }))
    ledger = _FakeLedger(tmp_path / "paper_positions.jsonl", _open_position())
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "evaluate_operational_reliability", lambda **kwargs: {
        "ready": True, "blockers": [],
    })
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: _exit_plan(
        should_exit=True, mtm=Decimal("0"), switching=Decimal("0.5"),
    ))
    authorization = SimpleNamespace(
        authorization_mode="exploratory_paper_only",
        forecast=None,
        decision=None,
    )
    monkeypatch.setattr(module, "build_candidate_authorization", lambda **kwargs: (authorization, {}))
    report = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="exit-only",
        forecast_report=forecast, depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "SWITCH"
    assert report["cycle"]["paper_positions_closed_this_cycle"] == 1
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 1
    assert ledger.entries == 1
    assert report["portfolio"]["open_positions_count"] == 1



def test_switch_requires_a_validated_remaining_value_for_current_position(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 100.0, "open_positions_count": 1,
        "peak_equity_usdt": 100.0, "max_drawdown_pct": 0.0,
    }))
    (state / "paper_positions.jsonl").write_text("")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"input_present": True, "counts": {}}))
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"ALT": {"holdout_validated": True}},
    }))
    ledger = _FakeLedger(tmp_path / "paper_positions.jsonl", _open_position())
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: _exit_plan(
        should_exit=False, mtm=Decimal("0"), switching=Decimal("0"),
    ))
    authorization = SimpleNamespace(
        decision=SimpleNamespace(expected_net_pnl_usdt=Decimal("100")),
        frictions=SimpleNamespace(
            entry_fees_usdt=Decimal("0"), entry_slippage_usdt=Decimal("0"),
        ),
    )
    monkeypatch.setattr(module, "build_candidate_authorization", lambda **kwargs: (authorization, {}))
    report = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="unknown-hold-value",
        forecast_report=forecast, depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "HOLD"
    assert report["cycle"]["paper_positions_closed_this_cycle"] == 0
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 0
    assert ledger.entries == 0



def test_cycle_drops_shadow_stage_holdout_blocker_after_forecast_validation(tmp_path):
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "activation_blockers": [
            "matured non-overlapping 24h training and independent holdout evidence",
            "multi-day scheduled capture, state persistence and gap-recovery reliability evidence",
        ],
    }), encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {},
    }), encoding="utf-8")

    report = run_cycle(
        observation_summary=summary,
        state_dir=tmp_path / "state",
        run_id="validated-forecast",
        forecast_report=forecast,
    )

    assert "matured non-overlapping 24h training and independent holdout evidence" not in report["cycle"]["activation_blockers"]
    assert "multi-day scheduled capture, state persistence and gap-recovery reliability evidence" not in report["cycle"]["activation_blockers"]
    assert report["cycle"]["operational_reliability"]["ready"] is False
    assert report["cycle"]["operational_warnings"]



def test_switch_rejects_full_horizon_forecast_when_current_position_has_shorter_remaining_horizon(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 100.0, "open_positions_count": 1,
        "peak_equity_usdt": 100.0, "max_drawdown_pct": 0.0,
    }))
    (state / "paper_positions.jsonl").write_text("")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"input_present": True, "counts": {}}))
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"BTC": {"holdout_validated": True}, "ALT": {"holdout_validated": True}},
    }))
    ledger = _FakeLedger(tmp_path / "paper_positions.jsonl", _open_position())
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: _exit_plan(
        should_exit=False, mtm=Decimal("0"), switching=Decimal("0"),
        remaining=Decimal("8"),
    ))
    def authorization(**kwargs):
        expected = Decimal("0.1") if kwargs["asset"] == "BTC" else Decimal("100")
        return SimpleNamespace(
            decision=SimpleNamespace(expected_net_pnl_usdt=expected),
            frictions=SimpleNamespace(entry_fees_usdt=Decimal("0"), entry_slippage_usdt=Decimal("0")),
            forecast=SimpleNamespace(horizon_hours=24),
        ), {}
    monkeypatch.setattr(module, "build_candidate_authorization", authorization)
    report = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="horizon-mismatch",
        forecast_report=forecast, depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "HOLD"
    assert report["cycle"]["portfolio_decision"]["switching_evaluation"]["horizon_matched"] is False
    assert ledger.entries == 0


def test_failed_reentry_after_switch_exit_is_recorded_as_exit_not_hold(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    state = tmp_path / "state"
    state.mkdir()
    (state / "portfolio_state.json").write_text(json.dumps({
        "initial_capital_usdt": 100.0, "open_positions_count": 1,
        "peak_equity_usdt": 100.0, "max_drawdown_pct": 0.0,
    }))
    (state / "paper_positions.jsonl").write_text("")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "diagnostic_ranked_candidates": [_screened_candidate("BTC"), _screened_candidate("ALT", spread="-0.8")],
    }), encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"BTC": {"holdout_validated": True}, "ALT": {"holdout_validated": True}},
    }))
    ledger = _FakeLedger(tmp_path / "paper_positions.jsonl", _open_position())
    ledger.fail_entry = True
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "evaluate_operational_reliability", lambda **kwargs: {
        "ready": True, "blockers": [],
    })
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: _exit_plan(
        should_exit=True, mtm=Decimal("0"), switching=Decimal("0"),
    ))
    def authorization(**kwargs):
        asset = kwargs["asset"]
        return SimpleNamespace(
            decision=SimpleNamespace(expected_net_pnl_usdt=Decimal("0.1") if asset == "BTC" else Decimal("100")),
            frictions=SimpleNamespace(entry_fees_usdt=Decimal("0"), entry_slippage_usdt=Decimal("0")),
            forecast=SimpleNamespace(horizon_hours=24),
        ), {}
    monkeypatch.setattr(module, "build_candidate_authorization", authorization)
    report = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="switch-reentry-failed",
        forecast_report=forecast, depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "EXIT"
    assert report["cycle"]["paper_positions_closed_this_cycle"] == 1
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 0
    assert report["portfolio"]["open_positions_count"] == 0
    assert any("failed after closing" in blocker for blocker in report["cycle"]["activation_blockers"])



def test_ledger_rejection_is_audited_without_aborting_cycle(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    class RejectingLedger:
        open_positions = ()
        closed_positions = ()

        def __init__(self, path):
            pass

        @property
        def venue_balances_usdt(self):
            return {"bitget": Decimal("5"), "mexc": Decimal("5")}

        def book_entry(self, **kwargs):
            raise ValueError("insufficient_prefunded_bitget_margin_and_entry_fee")

    state = tmp_path / "state"
    state.mkdir()
    (state / "paper_positions.jsonl").write_text("", encoding="utf-8")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "diagnostic_ranked_candidates": [_screened_candidate("BTC")],
    }), encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"BTC": {"holdout_validated": True}},
    }), encoding="utf-8")
    authorization = SimpleNamespace(
        decision=SimpleNamespace(expected_net_pnl_usdt=Decimal("0.05")),
    )
    monkeypatch.setattr(module, "PaperLedger", RejectingLedger)
    monkeypatch.setattr(module, "evaluate_operational_reliability", lambda **kwargs: {
        "ready": True, "blockers": [],
    })
    monkeypatch.setattr(
        module, "build_candidate_authorization",
        lambda **kwargs: (authorization, {"base_asset": "BTC"}),
    )
    report = module.run_cycle(
        observation_summary=summary,
        state_dir=state,
        run_id="ledger-reject",
        forecast_report=forecast,
        depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "NO_TRADE"
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 0
    assert any("insufficient_prefunded_bitget_margin" in item
               for item in report["cycle"]["activation_blockers"])
    assert report["portfolio"]["open_positions_count"] == 0



def test_operational_reliability_is_monitoring_only_when_candidate_is_authorized(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    class CountingLedger:
        open_positions = ()
        closed_positions = ()

        def __init__(self, path):
            self.entries = 0

        def book_entry(self, **kwargs):
            self.entries += 1

    state = tmp_path / "state"
    state.mkdir()
    (state / "paper_positions.jsonl").write_text("", encoding="utf-8")
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "diagnostic_ranked_candidates": [_screened_candidate("BTC")],
    }), encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"BTC": {"holdout_validated": True}},
    }), encoding="utf-8")
    ledger = CountingLedger(tmp_path / "paper_positions.jsonl")
    authorization = SimpleNamespace(
        authorization_mode="exploratory_paper_only",
        forecast=None,
        decision=None,
    )
    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(
        module, "evaluate_operational_reliability",
        lambda **kwargs: {"ready": False, "blockers": ["multi-day reliability evidence incomplete"]},
    )
    monkeypatch.setattr(
        module, "build_candidate_authorization",
        lambda **kwargs: (authorization, {"base_asset": "BTC"}),
    )
    report = module.run_cycle(
        observation_summary=summary,
        state_dir=state,
        run_id="reliability-gate",
        forecast_report=forecast,
        depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
    )
    assert report["cycle"]["decision"] == "ENTER"
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 1
    assert ledger.entries == 1
    assert "multi-day reliability evidence incomplete" in report["cycle"]["operational_warnings"]
    assert "multi-day reliability evidence incomplete" not in report["cycle"]["activation_blockers"]



def _real_cycle_authorization(now_ms):
    from exchange_convergence.execution import BookFill, build_marketable_pair_entry
    from exchange_convergence.models import BookLevel, Exchange, OrderBook, OrderSide
    from exchange_convergence.profitability import (
        ConvergenceForecast, ForecastScenario, ForecastValidationEvidence,
        FillCostInput, authorize_pair_entry,
    )

    bitget = OrderBook(
        exchange=Exchange.BITGET, symbol="BTCUSDT",
        exchange_timestamp_ms=now_ms - 50, received_timestamp_ms=now_ms - 20,
        bids=(BookLevel(Decimal("99"), Decimal("10")),),
        asks=(BookLevel(Decimal("101"), Decimal("10")),),
    )
    mexc = OrderBook(
        exchange=Exchange.MEXC, symbol="BTC_USDT",
        exchange_timestamp_ms=now_ms - 60, received_timestamp_ms=now_ms - 10,
        bids=(BookLevel(Decimal("99"), Decimal("10")),),
        asks=(BookLevel(Decimal("101"), Decimal("10")),),
    )
    pair = build_marketable_pair_entry(
        rich_venue="bitget", bitget_book=bitget, mexc_book=mexc,
        target_notional_per_leg_usdt=Decimal("9.98"),
    )
    entry = (
        FillCostInput(pair.rich_fill, bitget.mid_price, Decimal("0.0001")),
        FillCostInput(pair.cheap_fill, mexc.mid_price, Decimal("0.0001")),
    )
    exit_fills = (
        FillCostInput(
            BookFill(
                OrderSide.BUY, pair.rich_fill.quantity_base,
                pair.rich_fill.quantity_base * Decimal("101"),
                Decimal("101"), Decimal("101"),
            ),
            bitget.mid_price, Decimal("0.0001"),
        ),
        FillCostInput(
            BookFill(
                OrderSide.SELL, pair.cheap_fill.quantity_base,
                pair.cheap_fill.quantity_base * Decimal("99"),
                Decimal("99"), Decimal("99"),
            ),
            mexc.mid_price, Decimal("0.0001"),
        ),
    )
    evidence = ForecastValidationEvidence(
        holdout_id="cycle-integration-holdout",
        report_sha256="c" * 64,
        training_data_end_ms=now_ms - 3_000,
        holdout_start_ms=now_ms - 2_999,
        holdout_end_ms=now_ms - 1_000,
        validated_at_ms=now_ms - 100,
        holdout_observation_count=100,
        probability_calibration_error=Decimal("0.05"),
        maximum_calibration_error=Decimal("0.10"),
    )
    forecast = ConvergenceForecast(
        horizon="24h", model_id="cycle-integration-model",
        holdout_id=evidence.holdout_id, out_of_sample_validated=True,
        calibration_observation_count=100, validation_evidence=evidence,
        scenarios=(
            ForecastScenario("convergence", Decimal("0.9"), Decimal("1.0")),
            ForecastScenario("adverse", Decimal("0.1"), Decimal("-0.2")),
        ),
    )
    authorization = authorize_pair_entry(
        pair_entry=pair, bitget_book=bitget, mexc_book=mexc,
        entry_fills=entry, exit_fills=exit_fills,
        funding_cash_flow_usdt=Decimal("0"),
        transfer_fees_usdt=Decimal("0"),
        capital_opportunity_cost_usdt=Decimal("0"),
        execution_delay_cost_usdt=Decimal("0"),
        capital_lockup_cost_usdt=Decimal("0"),
        cancel_replace_costs_usdt=Decimal("0"),
        legging_risk_reserve_usdt=Decimal("0"),
        emergency_exit_reserve_usdt=Decimal("0"),
        model_uncertainty_reserve_usdt=Decimal("0"),
        other_costs_usdt=Decimal("0"),
        now_ms=now_ms, bitget_clock_offset_ms=0, mexc_clock_offset_ms=0,
        forecast=forecast, minimum_net_profit_usdt=Decimal("0.01"),
    )
    return authorization


def test_unified_cycle_enters_exits_and_reconstructs_real_paper_ledger(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module
    from exchange_convergence.execution import BookFill
    from exchange_convergence.models import BookLevel, Exchange, OrderBook, OrderSide
    from exchange_convergence.paper import PaperLedger
    from exchange_convergence.profitability import FillCostInput

    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    authorization = _real_cycle_authorization(now_ms)
    state = tmp_path / "state"
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {},
        "diagnostic_ranked_candidates": [_screened_candidate("BTC", timestamp_ms=1_796_126_400_000)],
    }), encoding="utf-8")
    forecast = tmp_path / "forecast.json"
    forecast.write_text(json.dumps({
        "holdout_validated": True,
        "candidate_forecasts": {"BTC": {"holdout_validated": True}},
    }), encoding="utf-8")
    monkeypatch.setattr(
        module, "evaluate_operational_reliability",
        lambda **kwargs: {"ready": True, "blockers": []},
    )
    monkeypatch.setattr(
        module, "build_candidate_authorization",
        lambda **kwargs: (authorization, {"base_asset": "BTC"}),
    )

    entered = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="integration-enter",
        forecast_report=forecast, depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl", now=now,
    )
    assert entered["cycle"]["decision"] == "ENTER"
    assert entered["cycle"]["paper_positions_opened_this_cycle"] == 1
    assert entered["portfolio"]["open_positions_count"] == 1

    position = PaperLedger(state / "paper_positions.jsonl").open_positions[0]
    exit_now = now + timedelta(hours=1)
    exit_now_ms = int(exit_now.timestamp() * 1000)
    bitget = OrderBook(
        exchange=Exchange.BITGET, symbol="BTCUSDT",
        exchange_timestamp_ms=exit_now_ms - 50, received_timestamp_ms=exit_now_ms - 20,
        bids=(BookLevel(Decimal("99"), Decimal("10")),),
        asks=(BookLevel(Decimal("101"), Decimal("10")),),
    )
    mexc = OrderBook(
        exchange=Exchange.MEXC, symbol="BTC_USDT",
        exchange_timestamp_ms=exit_now_ms - 60, received_timestamp_ms=exit_now_ms - 10,
        bids=(BookLevel(Decimal("99"), Decimal("10")),),
        asks=(BookLevel(Decimal("101"), Decimal("10")),),
    )
    rich_exit = FillCostInput(
        BookFill(
            OrderSide.BUY, position.rich_entry_fill.quantity_base,
            position.rich_entry_fill.quantity_base * Decimal("101"),
            Decimal("101"), Decimal("101"),
        ),
        bitget.mid_price, Decimal("0.0001"),
    )
    cheap_exit = FillCostInput(
        BookFill(
            OrderSide.SELL, position.cheap_entry_fill.quantity_base,
            position.cheap_entry_fill.quantity_base * Decimal("99"),
            Decimal("99"), Decimal("99"),
        ),
        mexc.mid_price, Decimal("0.0001"),
    )
    monkeypatch.setattr(module, "build_exit_plan", lambda **kwargs: SimpleNamespace(
        should_exit=True, reason="integration test exit",
        mark_to_market_pnl_usdt=Decimal("-0.4"),
        net_mark_to_market_pnl_usdt=Decimal("-0.4"),
        switching_cost_usdt=Decimal("0"),
        remaining_horizon_hours=Decimal("23"),
        bitget_book=bitget, mexc_book=mexc,
        bitget_clock_offset_ms=0, mexc_clock_offset_ms=0,
        bitget_clock_uncertainty_ms=0, mexc_clock_uncertainty_ms=0,
        rich_exit=rich_exit, cheap_exit=cheap_exit,
        funding_cash_flow_usdt=Decimal("0"),
        additional_costs_usdt=Decimal("0"),
        funding_cash_flow_by_venue_usdt={"bitget": Decimal("0"), "mexc": Decimal("0")},
        additional_costs_by_venue_usdt={"bitget": Decimal("0"), "mexc": Decimal("0")},
    ))
    closed = module.run_cycle(
        observation_summary=summary, state_dir=state, run_id="integration-exit",
        depth_dir=tmp_path / "depth", funding_observations=tmp_path / "funding.jsonl",
        now=exit_now,
    )
    restored = PaperLedger(state / "paper_positions.jsonl")
    assert closed["cycle"]["decision"] == "EXIT"
    assert closed["cycle"]["paper_positions_closed_this_cycle"] == 1
    assert closed["portfolio"]["open_positions_count"] == 0
    assert len(restored.open_positions) == 0
    assert len(restored.closed_positions) == 1
    events = [
        json.loads(line)
        for line in (state / "paper_positions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [event["event"] for event in events] == ["paper_entry", "paper_exit"]



def test_cycle_attempts_screened_candidate_without_validated_forecast(tmp_path, monkeypatch):
    from exchange_convergence import paper_cycle as module

    candidate = {
        "base_asset": "EVAA",
        "quality_pass": True,
        "observed_at_ms": 1_798_000_000_000,
        "signed_spread_100_ln": "-0.375",
        "rich_venue": "mexc",
    }
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "input_present": True,
        "counts": {"quality_pass_observations": 1},
        "unique_assets_with_quality_pass": 1,
        "diagnostic_ranked_candidates": [candidate],
        "activation_blockers": [
            "matured non-overlapping 24h training and independent holdout evidence"
        ],
    }), encoding="utf-8")

    class _ExploratoryLedger:
        def __init__(self):
            self.positions = []
            self.closed_positions = []

        @property
        def open_positions(self):
            return tuple(self.positions)

        @property
        def venue_balances_usdt(self):
            return {"bitget": Decimal("50"), "mexc": Decimal("50")}

        @property
        def reserved_margin_by_venue_usdt(self):
            return {"bitget": Decimal("0"), "mexc": Decimal("0")}

        @property
        def available_margin_by_venue_usdt(self):
            return self.venue_balances_usdt

        def book_entry(self, **kwargs):
            self.positions.append(SimpleNamespace(
                position_id=kwargs["position_id"],
                symbol=kwargs["symbol"],
                rich_venue="mexc",
                entry_timestamp_ms=kwargs["entry_timestamp_ms"],
            ))

    ledger = _ExploratoryLedger()
    observed = {}

    def _build(**kwargs):
        observed.update(kwargs)
        return (
            SimpleNamespace(
                authorization_mode="exploratory_paper_only",
                forecast=None,
                decision=None,
            ),
            {"absolute_observed_spread_100_ln": "0.375"},
        )

    monkeypatch.setattr(module, "PaperLedger", lambda path: ledger)
    monkeypatch.setattr(module, "build_candidate_authorization", _build)
    monkeypatch.setattr(module, "evaluate_operational_reliability", lambda **kwargs: {
        "ready": False, "blockers": ["operational warning only"],
    })
    report = module.run_cycle(
        observation_summary=summary,
        state_dir=tmp_path / "state",
        run_id="exploratory-without-forecast",
        depth_dir=tmp_path / "depth",
        funding_observations=tmp_path / "funding.jsonl",
        now=datetime(2026, 12, 3, tzinfo=timezone.utc),
    )
    assert observed["candidate_forecast"] is None
    assert observed["forecast_report"] is None
    assert observed["candidate_observation"] == candidate
    assert report["cycle"]["paper_entry_authorized"] is True
    assert report["cycle"]["decision"] == "ENTER"
    assert report["cycle"]["paper_positions_opened_this_cycle"] == 1
    assert report["portfolio"]["strategy_entry_mode"] == "exploratory_execution_gated_paper_only"
