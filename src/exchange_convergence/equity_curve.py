"""Append-only, auditable mark-to-market equity curve for the paper portfolio.

The curve records one point per completed paper cycle. Missing marks remain
missing; they are never forward-filled or replaced with synthetic returns.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape


FIELDS = (
    "timestamp_utc",
    "cycle_id",
    "equity_usdt",
    "realized_equity_usdt",
    "realized_pnl_usdt",
    "unrealized_pnl_usdt",
    "peak_equity_usdt",
    "drawdown_pct",
    "open_positions_count",
    "decision",
    "mark_status",
)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _point_from_cycle(row: dict[str, Any], initial_capital: float) -> dict[str, Any]:
    """Reconstruct only legacy cycles that are provably trade-free."""
    timestamp = str(row.get("timestamp_utc") or "")
    cycle_id = str(row.get("cycle_id") or "")
    nested_decision = row.get("portfolio_decision")
    decision = str(
        row.get("decision")
        or (nested_decision.get("decision") if isinstance(nested_decision, dict) else None)
        or "NO_TRADE"
    )
    return {
        "timestamp_utc": timestamp,
        "cycle_id": cycle_id,
        "equity_usdt": initial_capital,
        "realized_equity_usdt": initial_capital,
        "realized_pnl_usdt": 0.0,
        "unrealized_pnl_usdt": 0.0,
        "peak_equity_usdt": initial_capital,
        "drawdown_pct": 0.0,
        "open_positions_count": 0,
        "decision": decision,
        "mark_status": "legacy_reconstructed_no_trade",
    }


def _write_csv(path: Path, points: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({key: point.get(key) for key in FIELDS} for point in points)


def _write_svg(path: Path, points: list[dict[str, Any]]) -> None:
    width, height = 1000, 420
    left, right, top, bottom = 82, 28, 30, 66
    plot_w, plot_h = width - left - right, height - top - bottom
    valid = [(i, _number(p.get("equity_usdt"))) for i, p in enumerate(points)]
    valid = [(i, value) for i, value in valid if value is not None]
    if valid:
        values = [value for _, value in valid]
        low, high = min(values), max(values)
        pad = max((high - low) * 0.12, abs(high) * 0.002, 0.01)
        low, high = low - pad, high + pad
        def xy(index: int, value: float) -> tuple[float, float]:
            x = left + (index / max(1, len(points) - 1)) * plot_w
            y = top + (high - value) / (high - low) * plot_h
            return x, y
        segments: list[str] = []
        current: list[str] = []
        for index, value in enumerate(points):
            number = _number(value.get("equity_usdt"))
            if number is None:
                if current:
                    segments.append(" ".join(current))
                    current = []
                continue
            x, y = xy(index, number)
            current.append(f"{x:.2f},{y:.2f}")
        if current:
            segments.append(" ".join(current))
        path_markup = "".join(
            f'<polyline points="{segment}" fill="none" stroke="#2563eb" '
            'stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>'
            for segment in segments
        )
        min_label, max_label = f"{low:.4f}", f"{high:.4f}"
    else:
        path_markup = ""
        min_label = max_label = "no valid marks"
    latest = next(
        (p for p in reversed(points) if _number(p.get("equity_usdt")) is not None),
        None,
    )
    latest_label = (
        f'{_number(latest["equity_usdt"]):.4f} USDT' if latest else "Mark unavailable"
    )
    title = "Paper portfolio equity"
    subtitle = (
        f'{len(points)} cycle points · {len(valid)} valid marks · '
        f'{escape(str(points[-1].get("timestamp_utc", ""))) if points else "no cycles"}'
    )
    initial_value = _number(points[0].get("equity_usdt")) if points else None
    initial_label = f"{initial_value:.4f} USDT" if initial_value is not None else "Unavailable"
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="{left}" y="22" font-family="Arial,sans-serif" font-size="18" font-weight="bold" fill="#111827">{title}</text>
<text x="{left}" y="43" font-family="Arial,sans-serif" font-size="11" fill="#6b7280">{escape(subtitle)}</text>
<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}" stroke="#d1d5db"/>
<line x1="{left}" y1="{top + plot_h}" x2="{width-right}" y2="{top + plot_h}" stroke="#d1d5db"/>
<line x1="{left}" y1="{top + plot_h/2:.2f}" x2="{width-right}" y2="{top + plot_h/2:.2f}" stroke="#e5e7eb" stroke-dasharray="4 4"/>
<text x="8" y="{top+4}" font-family="Arial,sans-serif" font-size="11" fill="#6b7280">{escape(max_label)}</text>
<text x="8" y="{top+plot_h}" font-family="Arial,sans-serif" font-size="11" fill="#6b7280">{escape(min_label)}</text>
{path_markup}
<text x="{left}" y="{height-26}" font-family="Arial,sans-serif" font-size="12" fill="#374151">Initial: {escape(initial_label)}</text>
<text x="{width-right}" y="{height-26}" text-anchor="end" font-family="Arial,sans-serif" font-size="12" font-weight="bold" fill="#111827">Latest: {escape(latest_label)}</text>
</svg>
"""
    path.write_text(svg, encoding="utf-8")


def update_equity_curve(
    state_dir: Path,
    *,
    cycle: dict[str, Any],
    portfolio: dict[str, Any],
    initial_capital_usdt: float,
) -> dict[str, Any]:
    """Bootstrap legacy flat history when provable, then append one point/cycle."""
    state_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = state_dir / "equity_curve.jsonl"
    points = _read_jsonl(jsonl_path)
    curve_already_persisted = jsonl_path.exists() and jsonl_path.stat().st_size > 0
    known_ids = {str(point.get("cycle_id")) for point in points if point.get("cycle_id")}

    if not points:
        current_cycle_id = str(cycle.get("cycle_id") or "")
        legacy_cycles = [
            row for row in _read_jsonl(state_dir / "paper_cycle_events.jsonl")
            if str(row.get("cycle_id") or "") != current_cycle_id
        ]
        position_events = _read_jsonl(state_dir / "paper_positions.jsonl")
        provably_no_trades = (
            not position_events
            and all(
                int(row.get("paper_positions_opened_this_cycle", 0) or 0) == 0
                and int(row.get("paper_positions_closed_this_cycle", 0) or 0) == 0
                for row in legacy_cycles
            )
        )
        if provably_no_trades:
            points = [
                _point_from_cycle(row, initial_capital_usdt)
                for row in legacy_cycles
                if row.get("cycle_id") and row.get("timestamp_utc")
            ]
            known_ids = {str(point["cycle_id"]) for point in points}
        elif legacy_cycles:
            first = legacy_cycles[0]
            points = [{
                "timestamp_utc": str(first.get("timestamp_utc") or ""),
                "cycle_id": "legacy-initial-capital",
                "equity_usdt": initial_capital_usdt,
                "realized_equity_usdt": initial_capital_usdt,
                "realized_pnl_usdt": 0.0,
                "unrealized_pnl_usdt": None,
                "peak_equity_usdt": initial_capital_usdt,
                "drawdown_pct": None,
                "open_positions_count": None,
                "decision": "LEGACY_BASELINE",
                "mark_status": "legacy_trade_history_not_reconstructable",
            }]
            known_ids = {"legacy-initial-capital"}

    cycle_id = str(cycle.get("cycle_id") or "")
    new_point: dict[str, Any] | None = None
    if cycle_id and cycle_id not in known_ids:
        equity = _number(portfolio.get("equity_usdt"))
        peak = _number(portfolio.get("peak_equity_usdt"))
        drawdown = (
            max(0.0, (peak - equity) / peak * 100.0)
            if equity is not None and peak is not None and peak > 0
            else None
        )
        new_point = {
            "timestamp_utc": str(cycle.get("timestamp_utc") or ""),
            "cycle_id": cycle_id,
            "equity_usdt": equity,
            "realized_equity_usdt": _number(portfolio.get("realized_equity_usdt")),
            "realized_pnl_usdt": _number(portfolio.get("realized_pnl_usdt")),
            "unrealized_pnl_usdt": _number(portfolio.get("unrealized_pnl_usdt")),
            "peak_equity_usdt": peak,
            "drawdown_pct": drawdown,
            "open_positions_count": int(portfolio.get("open_positions_count", 0) or 0),
            "decision": str(cycle.get("decision") or "UNKNOWN"),
            "mark_status": str(portfolio.get("equity_status") or "unknown"),
        }
        points.append(new_point)

    if not curve_already_persisted:
        with jsonl_path.open("w", encoding="utf-8") as handle:
            for point in points:
                handle.write(json.dumps(point, sort_keys=True, separators=(",", ":")) + "\n")
    elif new_point is not None:
        with jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(new_point, sort_keys=True, separators=(",", ":")) + "\n")
    _write_csv(state_dir / "equity_curve.csv", points)
    _write_svg(state_dir / "equity_curve.svg", points)
    valid = [point for point in points if _number(point.get("equity_usdt")) is not None]
    return {
        "point_count": len(points),
        "valid_mark_count": len(valid),
        "latest_equity_usdt": valid[-1].get("equity_usdt") if valid else None,
        "latest_mark_status": points[-1].get("mark_status") if points else "no_points",
        "jsonl_path": str(jsonl_path),
        "csv_path": str(state_dir / "equity_curve.csv"),
        "svg_path": str(state_dir / "equity_curve.svg"),
    }
