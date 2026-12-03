"""Operational reliability gate for scheduled paper-cycle activation."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WINDOW_DAYS = 7
MIN_CAPTURE_CYCLES = 24
MIN_CAPTURE_DAYS = 3
MAX_CAPTURE_GAP_HOURS = 26
MIN_CANARY_RUNS = 12
MIN_CANARY_DAYS = 3
MIN_CANARY_SUCCESS_RATE = 0.95


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if path.exists():
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        rows.append(row)
                except json.JSONDecodeError:
                    continue
    return rows


def _timestamp_ms(value: Any) -> int | None:
    try:
        if isinstance(value, (int, float)):
            return int(value)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def evaluate_operational_reliability(
    *,
    state_dir: Path,
    previous_portfolio: dict[str, Any],
    canary_summary_path: Path | None,
    run_id: str,
    run_attempt: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate rolling multi-day capture, persisted state and protocol-canary evidence."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    cutoff_ms = now_ms - WINDOW_DAYS * 86_400_000
    history_path = state_dir / "incremental_depth_canary_history.jsonl"
    history = _read_jsonl(history_path)
    cycle_id = f"{run_id}:{run_attempt}"
    seen = {str(row.get("cycle_id")) for row in history}

    summary: dict[str, Any] = {}
    reason = "summary_missing"
    if canary_summary_path is not None and canary_summary_path.exists():
        try:
            value = json.loads(canary_summary_path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                summary = value
                reason = ""
            else:
                reason = "summary_not_object"
        except (OSError, json.JSONDecodeError):
            reason = "summary_unreadable"

    if cycle_id not in seen:
        mexc = summary.get("mexc") if isinstance(summary.get("mexc"), dict) else {}
        bitget = summary.get("bitget") if isinstance(summary.get("bitget"), dict) else {}
        record = {
            "cycle_id": cycle_id,
            "completed_at_ms": int(summary.get("completed_at_utc_ms", now_ms) or now_ms),
            "protocol_canary_pass": summary.get("protocol_canary_pass") is True,
            "synthetic_gap_recovery_pass": (
                isinstance(summary.get("synthetic_gap_recovery_self_test"), dict)
                and summary["synthetic_gap_recovery_self_test"].get("passed") is True
            ),
            "mexc_depth_commit_recovery_events": int(
                mexc.get("depth_commit_recovery_events", 0) or 0
            ),
            # The canary summary exposes updates_applied; retain the older
            # updates key as a compatibility fallback for previously generated summaries.
            "bitget_updates": int(bitget.get("updates_applied", bitget.get("updates", 0)) or 0),
            "mexc_updates": int(mexc.get("updates_applied", mexc.get("updates", 0)) or 0),
            # Keep protocol failures in durable history so reliability dips are diagnosable.
            "protocol_errors": {
                str(venue): str(error)
                for venue, error in (
                    summary.get("errors", {}).items()
                    if isinstance(summary.get("errors"), dict)
                    else ()
                )
            },
            "reason": reason or None,
        }
        history_path.parent.mkdir(parents=True, exist_ok=True)
        with history_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        history.append(record)

    canary_recent = []
    for row in history:
        stamp = _timestamp_ms(row.get("completed_at_ms"))
        # Older records predate the synthetic gap-recovery self-test. They
        # are neither passes nor failures for the newer, stricter canary
        # definition and must not dilute its measured success rate.
        fully_evaluated = isinstance(row.get("synthetic_gap_recovery_pass"), bool)
        if fully_evaluated and stamp is not None and cutoff_ms <= stamp <= now_ms:
            canary_recent.append((stamp, row))
    canary_successes = sum(
        row.get("protocol_canary_pass") is True
        and row.get("synthetic_gap_recovery_pass") is True
        for _, row in canary_recent
    )
    canary_count = len(canary_recent)
    canary_days = {
        datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).date().isoformat()
        for stamp, _ in canary_recent
    }
    canary_rate = canary_successes / canary_count if canary_count else 0.0

    cycles = _read_jsonl(state_dir / "paper_cycle_events.jsonl")
    capture = []
    persisted = []
    for row in cycles:
        stamp = _timestamp_ms(row.get("timestamp_utc"))
        if stamp is None:
            continue
        persisted.append((stamp, row))
        if (
            cutoff_ms <= stamp <= now_ms
            and row.get("capture_input_present") is True
            and int(row.get("quality_pass_observations", 0) or 0) > 0
        ):
            capture.append((stamp, row))
    capture.sort(key=lambda item: item[0])
    capture_days = {
        datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).date().isoformat()
        for stamp, _ in capture
    }
    gaps = [
        (right[0] - left[0]) / 3_600_000
        for left, right in zip(capture, capture[1:])
    ]
    max_gap = max(gaps) if gaps else None

    persisted.sort(key=lambda item: item[0])
    latest_id = str(persisted[-1][1].get("cycle_id") or "") if persisted else ""
    state_id = str(previous_portfolio.get("last_cycle_id") or "")
    persistence = bool(latest_id and latest_id == state_id)

    blockers = []
    if len(capture) < MIN_CAPTURE_CYCLES:
        blockers.append(
            f"scheduled capture history: {len(capture)}/{MIN_CAPTURE_CYCLES} "
            f"successful cycles in {WINDOW_DAYS} days"
        )
    if len(capture_days) < MIN_CAPTURE_DAYS:
        blockers.append(
            f"scheduled capture history: {len(capture_days)}/{MIN_CAPTURE_DAYS} "
            "distinct UTC days"
        )
    if max_gap is None or max_gap > MAX_CAPTURE_GAP_HOURS:
        blockers.append(
            f"scheduled capture continuity: maximum observed cycle gap {max_gap}h "
            f"exceeds {MAX_CAPTURE_GAP_HOURS}h or is unmeasured"
        )
    if not persistence:
        blockers.append(
            "paper-state persistence: latest portfolio snapshot does not match "
            "the last persisted cycle ledger event"
        )
    if canary_count < MIN_CANARY_RUNS:
        blockers.append(
            f"incremental protocol canary history: {canary_count}/{MIN_CANARY_RUNS} "
            f"runs in {WINDOW_DAYS} days"
        )
    if len(canary_days) < MIN_CANARY_DAYS:
        blockers.append(
            f"incremental protocol canary history: {len(canary_days)}/{MIN_CANARY_DAYS} "
            "distinct UTC days"
        )
    if canary_rate < MIN_CANARY_SUCCESS_RATE:
        blockers.append(
            f"incremental protocol canary success rate: {canary_successes}/{canary_count} "
            f"below {MIN_CANARY_SUCCESS_RATE:.0%}"
        )

    return {
        "status": (
            "operational_reliability_gate_passed"
            if not blockers
            else "collecting_operational_reliability_evidence"
        ),
        "ready": not blockers,
        "window_days": WINDOW_DAYS,
        "capture_cycles": len(capture),
        "capture_days": len(capture_days),
        "max_capture_gap_hours": max_gap,
        "state_persistence_confirmed": persistence,
        "latest_persisted_cycle_id": latest_id or None,
        "portfolio_state_cycle_id": state_id or None,
        "canary_runs": canary_count,
        "canary_successes": canary_successes,
        "canary_success_rate": canary_rate,
        "canary_days": len(canary_days),
        "observed_mexc_gap_recovery_events": sum(
            int(row.get("mexc_depth_commit_recovery_events", 0) or 0)
            for _, row in canary_recent
        ),
        "scope": (
            "hourly full-universe capture, durable paper-state branch continuity, "
            "repeated single-symbol public incremental-protocol canary, and "
            "deterministic synthetic gap-recovery self-test; not a full-universe "
            "continuous-stream certification"
        ),
        "blockers": blockers,
        "canary_history_path": str(history_path),
    }
