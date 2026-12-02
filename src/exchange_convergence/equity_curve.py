"""Append-only, auditable mark-to-market equity curve for the paper portfolio.

The curve records one point per completed paper cycle. Missing marks remain
missing; they are never forward-filled or replaced with synthetic returns.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape


FIELDS = (
    "timestamp_utc",
    "cycle_id",
    "capital_contribution_usdt",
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
        "capital_contribution_usdt": 0.0,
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
        writer.writerows({
            key: point.get(key, 0.0 if key == "capital_contribution_usdt" else None)
            for key in FIELDS
        } for point in points)


def _capital_adjusted_performance(
    points: list[dict[str, Any]],
) -> tuple[float | None, float, float | None, float | None, float | None, float | None]:
    """Exclude funding contributions from strategy P&L and return calculations."""
    valid_equity = [
        value
        for point in points
        if (value := _number(point.get("equity_usdt"))) is not None
    ]
    total_contributions = sum(
        _number(point.get("capital_contribution_usdt")) or 0.0
        for point in points
    )
    if not valid_equity:
        return None, total_contributions, None, None, None, None
    original_capital = valid_equity[0]
    funded_capital = original_capital + total_contributions
    latest_equity = valid_equity[-1]
    net_pnl = latest_equity - funded_capital
    return_pct = net_pnl / funded_capital * 100.0 if funded_capital > 0 else None
    return (
        original_capital,
        total_contributions,
        funded_capital,
        latest_equity,
        net_pnl,
        return_pct,
    )


def _no_trade_baseline(points: list[dict[str, Any]]) -> bool:
    """Return true only when every recorded cycle is demonstrably trade-free."""
    if not points:
        return False
    for point in points:
        if str(point.get("decision") or "").upper() != "NO_TRADE":
            return False
        open_positions = _number(point.get("open_positions_count"))
        if open_positions is None or open_positions != 0:
            return False
        for field in ("realized_pnl_usdt", "unrealized_pnl_usdt"):
            pnl = _number(point.get(field))
            if pnl is None or abs(pnl) > 1e-12:
                return False
    return True


def _timestamp_label(value: Any) -> str:
    """Format timestamps consistently in UTC for chart axes."""
    raw = str(value or "")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%d %b %H:%M")
    except (TypeError, ValueError):
        return raw[:16] or "Unknown"


def _write_svg(path: Path, points: list[dict[str, Any]]) -> None:
    """Write a presentation-ready chart with readable axes and an honest activity status."""
    width, height = 1100, 700
    left, right, top, bottom = 100, 42, 190, 140
    plot_w, plot_h = width - left - right, height - top - bottom
    valid = [
        (index, _number(point.get("equity_usdt")))
        for index, point in enumerate(points)
    ]
    valid = [(index, value) for index, value in valid if value is not None]
    values = [value for _, value in valid]
    if values:
        low, high = min(values), max(values)
        span = high - low
        pad = (
            max(abs(high) * 0.02, 0.02)
            if span <= max(abs(high) * 1e-10, 1e-10)
            else max(span * 0.15, abs(high) * 0.001, 0.005)
        )
        low, high = low - pad, high + pad
    else:
        low, high = 0.0, 1.0

    def xy(index: int, value: float) -> tuple[float, float]:
        x = left + (index / max(1, len(points) - 1)) * plot_w
        y = top + (high - value) / (high - low) * plot_h
        return x, y

    # Break the curve at missing marks; do not imply continuity across unknown values.
    segments: list[str] = []
    current_segment: list[str] = []
    for index, point in enumerate(points):
        value = _number(point.get("equity_usdt"))
        if value is None:
            if current_segment:
                segments.append(" ".join(current_segment))
                current_segment = []
            continue
        x, y = xy(index, value)
        current_segment.append(f"{x:.2f},{y:.2f}")
    if current_segment:
        segments.append(" ".join(current_segment))
    curve_markup = "".join(
        f'<polyline points="{segment}" fill="none" stroke="#2563eb" '
        'stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>'
        for segment in segments
    )
    marker_markup = "".join(
        (
            f'<circle cx="{xy(index, value)[0]:.2f}" cy="{xy(index, value)[1]:.2f}" '
            f'r="{5 if position in (0, len(valid) - 1) else 2.4}" fill="#2563eb">'
            f'<title>{escape(str(points[index].get("timestamp_utc", "")))} · '
            f'{value:.6f} USDT</title></circle>'
        )
        for position, (index, value) in enumerate(valid)
    )

    y_grid: list[str] = []
    for tick in range(5):
        value = high - (high - low) * tick / 4
        y = top + plot_h * tick / 4
        label = f"{value:,.2f}" if abs(high - low) >= 0.01 else f"{value:,.4f}"
        y_grid.append(
            f'<line x1="{left}" y1="{y:.2f}" x2="{width-right}" y2="{y:.2f}" '
            'stroke="#e5e7eb" stroke-width="1"/>'
            f'<text x="{left-14}" y="{y+4:.2f}" text-anchor="end" '
            f'font-family="Arial,sans-serif" font-size="12" fill="#4b5563">{label}</text>'
        )

    x_ticks: list[str] = []
    if points:
        tick_indices = sorted({
            round(step * (len(points) - 1) / 4) for step in range(5)
        })
        for index in tick_indices:
            x, _ = xy(index, _number(points[index].get("equity_usdt")) or 0.0)
            label = escape(_timestamp_label(points[index].get("timestamp_utc")))
            x_ticks.append(
                f'<line x1="{x:.2f}" y1="{top+plot_h}" x2="{x:.2f}" '
                f'y2="{top+plot_h+6}" stroke="#9ca3af"/>'
                f'<text x="{x:.2f}" y="{top+plot_h+27}" text-anchor="middle" '
                'font-family="Arial,sans-serif" font-size="11" fill="#4b5563">'
                f'{label}</text>'
            )

    (
        initial,
        total_contributions,
        funded_capital,
        latest,
        net_pnl,
        return_pct,
    ) = _capital_adjusted_performance(points)
    drawdowns = [
        value for point in points
        if (value := _number(point.get("drawdown_pct"))) is not None
    ]
    max_drawdown = max(drawdowns) if drawdowns else None
    no_trades = _no_trade_baseline(points)

    def money(value: float | None) -> str:
        return f"{value:,.2f} USDT" if value is not None else "Unavailable"

    def percent(value: float | None) -> str:
        return f"{value:.2f}%" if value is not None else "Unavailable"

    status = "NO TRADES RECORDED" if no_trades else (
        "PAPER EQUITY" if valid else "NO VALID EQUITY MARKS"
    )
    status_fill = "#f3f4f6"
    status_text = "#374151"
    card_specs = [
        ("CAPITAL FUNDED", money(funded_capital)),
        ("LATEST EQUITY", money(latest)),
        ("NET P&L", money(net_pnl)),
        ("RETURN ON CAPITAL", percent(return_pct)),
        ("MAX DRAWDOWN", percent(max_drawdown)),
    ]
    card_width, card_gap = 180, 14
    cards: list[str] = []
    for index, (label, value) in enumerate(card_specs):
        x = left + index * (card_width + card_gap)
        cards.append(
            f'<rect x="{x}" y="91" width="{card_width}" height="72" rx="9" '
            'fill="#f9fafb" stroke="#e5e7eb"/>'
            f'<text x="{x+14}" y="116" font-family="Arial,sans-serif" '
            f'font-size="10" font-weight="bold" letter-spacing="0.5" '
            f'fill="#6b7280">{escape(label)}</text>'
            f'<text x="{x+14}" y="145" font-family="Arial,sans-serif" '
            f'font-size="17" font-weight="bold" fill="#111827">{escape(value)}</text>'
        )

    latest_timestamp = (
        escape(str(points[-1].get("timestamp_utc") or "")) if points else "No cycles yet"
    )
    subtitle = (
        f"{len(points)} completed cycle points · {len(valid)} valid equity marks · "
        f"latest mark {latest_timestamp} (UTC)"
    )
    if no_trades:
        contribution_note = (
            f" A separate {total_contributions:,.2f} USDT paper-capital contribution "
            "is funding, not trading profit."
            if total_contributions > 0 else ""
        )
        activity_note = (
            f"No trades recorded across {len(points)} cycles; all decisions were "
            "NO_TRADE, with zero open positions and zero trading P&L."
            f"{contribution_note} Funding is excluded from trading return."
        )
    else:
        activity_note = (
            "Marks are plotted only when equity is available. Missing marks create gaps; "
            "they are never forward-filled or replaced with synthetic returns."
        )
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<title>Exchange Convergence paper portfolio equity curve</title>
<desc>{escape(status)}. {escape(activity_note)}</desc>
<rect width="100%" height="100%" fill="#ffffff"/>
<text x="{left}" y="42" font-family="Arial,sans-serif" font-size="22" font-weight="bold" fill="#111827">Exchange Convergence — Paper Equity</text>
<text x="{left}" y="67" font-family="Arial,sans-serif" font-size="12" fill="#6b7280">{escape(subtitle)}</text>
<rect x="{width-280}" y="25" width="238" height="36" rx="18" fill="{status_fill}" stroke="#d1d5db"/>
<text x="{width-161}" y="48" text-anchor="middle" font-family="Arial,sans-serif" font-size="12" font-weight="bold" fill="{status_text}">{escape(status)}</text>
{''.join(cards)}
<text x="25" y="{top+plot_h/2}" transform="rotate(-90 25 {top+plot_h/2})" text-anchor="middle" font-family="Arial,sans-serif" font-size="12" fill="#374151">Equity (USDT)</text>
{''.join(y_grid)}
<line x1="{left}" y1="{top+plot_h}" x2="{width-right}" y2="{top+plot_h}" stroke="#9ca3af" stroke-width="1.2"/>
{''.join(x_ticks)}
{curve_markup}
{marker_markup}
<text x="{left}" y="{height-48}" font-family="Arial,sans-serif" font-size="11" fill="#6b7280">Completed paper cycle (UTC)</text>
<rect x="{left}" y="{height-34}" width="{plot_w}" height="1" fill="#e5e7eb"/>
<text x="{left}" y="{height-13}" font-family="Arial,sans-serif" font-size="11" fill="#4b5563">{escape(activity_note)}</text>
</svg>
"""
    path.write_text(svg, encoding="utf-8")


def _write_markdown(path: Path, points: list[dict[str, Any]]) -> None:
    """Write a plain-language report alongside the chart and machine-readable CSV."""
    valid = [
        (point, value)
        for point in points
        if (value := _number(point.get("equity_usdt"))) is not None
    ]
    (
        initial,
        total_contributions,
        funded_capital,
        latest,
        net_pnl,
        return_pct,
    ) = _capital_adjusted_performance(points)
    latest_point = valid[-1][0] if valid else None
    drawdowns = [
        value for point in points
        if (value := _number(point.get("drawdown_pct"))) is not None
    ]
    max_drawdown = max(drawdowns) if drawdowns else None
    latest_open = _number(latest_point.get("open_positions_count")) if latest_point else None
    latest_decision = str(latest_point.get("decision") or "Unavailable") if latest_point else "Unavailable"
    timestamp = str(latest_point.get("timestamp_utc") or "Unavailable") if latest_point else "Unavailable"
    no_trades = _no_trade_baseline(points)

    def money(value: float | None) -> str:
        return f"{value:,.2f} USDT" if value is not None else "Unavailable"

    def percent(value: float | None) -> str:
        return f"{value:.2f}%" if value is not None else "Unavailable"

    if no_trades:
        contribution_note = (
            f" The {money(total_contributions)} added in this period is a virtual "
            "paper-capital contribution, not trading profit."
            if total_contributions > 0 else ""
        )
        activity = (
            f"**No trades have been recorded in these {len(points)} cycles.** Every "
            "decision was NO_TRADE, no positions were open, and realized and "
            "unrealized P&L remained zero."
            f"{contribution_note} Capital contributions are excluded from trading P&L "
            "and return."
        )
    else:
        activity = (
            "The chart uses only recorded equity marks. Missing marks are left "
            "unavailable rather than forward-filled or converted into synthetic returns."
        )

    report = f"""# Exchange Convergence — live paper equity

**Latest mark (UTC):** {timestamp}

![Paper portfolio equity curve](equity_curve.svg)

## Performance summary

| Measure | Latest recorded value |
|---|---:|
| Original starting capital | {money(initial)} |
| Additional paper capital contributions | {money(total_contributions)} |
| Total capital funded | {money(funded_capital)} |
| Latest marked equity | {money(latest)} |
| Net trading P&L | {money(net_pnl)} |
| Return on funded capital | {percent(return_pct)} |
| Maximum recorded drawdown | {percent(max_drawdown)} |
| Completed cycle points | {len(points)} |
| Valid equity marks | {len(valid)} |
| Open positions at latest valid mark | {int(latest_open) if latest_open is not None else "Unavailable"} |
| Latest decision | **{latest_decision}** |

## What the curve means

{activity}

The CSV contains the cycle-by-cycle data. The append-only JSONL history on the paper-state branch is the canonical record; this report and the SVG are presentation views.

- [Open the SVG chart](equity_curve.svg)
- [Open the cycle-by-cycle CSV](equity_curve.csv)
- [Inspect the canonical JSONL ledger](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/blob/paper-state/equity_curve.jsonl)
"""
    path.write_text(report, encoding="utf-8")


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
                "capital_contribution_usdt": 0.0,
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
            "capital_contribution_usdt": (
                _number(portfolio.get("capital_contribution_this_cycle_usdt")) or 0.0
            ),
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
    _write_markdown(state_dir / "equity_curve.md", points)
    valid = [point for point in points if _number(point.get("equity_usdt")) is not None]
    return {
        "point_count": len(points),
        "valid_mark_count": len(valid),
        "latest_equity_usdt": valid[-1].get("equity_usdt") if valid else None,
        "latest_mark_status": points[-1].get("mark_status") if points else "no_points",
        "jsonl_path": str(jsonl_path),
        "csv_path": str(state_dir / "equity_curve.csv"),
        "svg_path": str(state_dir / "equity_curve.svg"),
        "markdown_path": str(state_dir / "equity_curve.md"),
    }
