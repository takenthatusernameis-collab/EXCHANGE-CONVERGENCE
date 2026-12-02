import json

from exchange_convergence.equity_curve import update_equity_curve


def test_bootstraps_trade_free_legacy_cycles_and_appends_current_point(tmp_path):
    events = [
        {"cycle_id": f"old-{i}", "timestamp_utc": f"2026-12-01T10:{i:02d}:00+00:00",
         "decision": "NO_TRADE", "paper_positions_opened_this_cycle": 0,
         "paper_positions_closed_this_cycle": 0}
        for i in range(3)
    ]
    (tmp_path / "paper_cycle_events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in events), encoding="utf-8"
    )
    (tmp_path / "paper_positions.jsonl").write_text("", encoding="utf-8")
    cycle = {"cycle_id": "new-1", "timestamp_utc": "2026-12-01T11:00:00+00:00",
             "decision": "NO_TRADE"}
    portfolio = {
        "equity_usdt": 10.0, "realized_equity_usdt": 10.0,
        "realized_pnl_usdt": 0.0, "unrealized_pnl_usdt": 0.0,
        "peak_equity_usdt": 10.0, "open_positions_count": 0,
        "equity_status": "realized_only_no_open_positions",
    }

    result = update_equity_curve(
        tmp_path, cycle=cycle, portfolio=portfolio, initial_capital_usdt=10.0
    )

    assert result["point_count"] == 4
    assert result["valid_mark_count"] == 4
    points = [
        json.loads(line)
        for line in (tmp_path / "equity_curve.jsonl").read_text().splitlines()
    ]
    assert [point["equity_usdt"] for point in points] == [10.0] * 4
    assert (tmp_path / "equity_curve.csv").is_file()
    svg = (tmp_path / "equity_curve.svg").read_text()
    assert "polyline" in svg
    assert "NO TRADES RECORDED" in svg
    assert "Completed paper cycle (UTC)" in svg
    report = (tmp_path / "equity_curve.md").read_text()
    assert "No trades have been recorded" in report
    assert "10.00 USDT" in report
    assert "Performance summary" in report


def test_curve_append_is_idempotent_and_missing_marks_are_not_forward_filled(tmp_path):
    cycle = {"cycle_id": "cycle-1", "timestamp_utc": "2026-12-01T11:00:00+00:00",
             "decision": "HOLD"}
    unavailable = {
        "equity_usdt": None, "realized_equity_usdt": 10.0,
        "realized_pnl_usdt": 0.0, "unrealized_pnl_usdt": None,
        "peak_equity_usdt": 10.0, "open_positions_count": 1,
        "equity_status": "unrealized_pnl_unavailable_fresh_cycle_not_yet_marked",
    }
    first = update_equity_curve(
        tmp_path, cycle=cycle, portfolio=unavailable, initial_capital_usdt=10.0
    )
    second = update_equity_curve(
        tmp_path, cycle=cycle, portfolio=unavailable, initial_capital_usdt=10.0
    )

    assert first["point_count"] == second["point_count"] == 1
    point = json.loads((tmp_path / "equity_curve.jsonl").read_text().strip())
    assert point["equity_usdt"] is None
    assert point["mark_status"] == unavailable["equity_status"]
    assert "NO VALID EQUITY MARKS" in (tmp_path / "equity_curve.svg").read_text()
    assert "unavailable rather than forward-filled" in (tmp_path / "equity_curve.md").read_text()
