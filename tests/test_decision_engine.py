from __future__ import annotations

import json
import math

from exchange_convergence.decision_engine import decide_cycle


def test_decision_engine_uses_only_trailing_history_and_never_promotes_descriptive_rates(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    rows = []
    for index in range(35):
        spread = index / 10
        rows.append({
            "base_asset": "BTC",
            "observed_at_ms": 1_700_000_000_000 + index * 60_000,
            "signed_spread_100_ln": str(spread),
            "bitget_mid": str(math.exp(spread / 100)),
            "mexc_mid": "1",
            "bitget_book_age_ms": 1000,
            "mexc_book_age_ms": 1200,
            "source_timestamp_skew_ms": 500,
            "quality_pass": True,
        })
    rows.append({
        "base_asset": "BTC",
        "observed_at_ms": 1_700_000_000_000 + 35 * 60_000,
        "signed_spread_100_ln": "8",
        "bitget_mid": str(math.exp(8 / 100)),
        "mexc_mid": "1",
        "bitget_book_age_ms": 1000,
        "mexc_book_age_ms": 1200,
        "source_timestamp_skew_ms": 500,
        "quality_pass": True,
    })
    (state / "research_observations.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    decision = decide_cycle(
        summary={"input_present": True},
        state_dir=state,
        previous_portfolio={"open_positions_count": 0},
    )
    assert decision["decision"] == "NO_TRADE"
    assert decision["entry_authorized"] is False
    candidate = decision["candidates"][0]
    assert candidate["observations_before_latest"] == 35
    assert candidate["latest_spread_100_ln"] == 8
    assert candidate["z_score"] is not None
    assert "forecast" in decision["activation_blockers"][0]


def test_decision_engine_preserves_existing_position_without_fabricating_exit(tmp_path):
    decision = decide_cycle(
        summary={"input_present": True},
        state_dir=tmp_path,
        previous_portfolio={"open_positions_count": 1},
    )
    assert decision["decision"] == "HOLD"
    assert decision["entry_authorized"] is False
    assert "fresh synchronized executable books" in decision["reason"]


def test_decision_engine_missing_capture_is_no_trade(tmp_path):
    decision = decide_cycle(
        summary={"input_present": False},
        state_dir=tmp_path,
        previous_portfolio={"open_positions_count": 0},
    )
    assert decision["decision"] == "NO_TRADE"
    assert decision["reason"] == "current paired market capture is missing"


def test_decision_engine_derives_funding_status_from_complete_summary(tmp_path):
    funding = tmp_path / "funding_summary.json"
    funding.write_text(json.dumps({
        "complete_for_all_pairs": True,
        "errors_count": 0,
    }), encoding="utf-8")
    decision = decide_cycle(
        summary={"input_present": True},
        state_dir=tmp_path / "state",
        previous_portfolio={"open_positions_count": 0},
        funding_summary_path=funding,
    )
    assert decision["evidence_inputs"]["funding_summary_status"] == "complete"
