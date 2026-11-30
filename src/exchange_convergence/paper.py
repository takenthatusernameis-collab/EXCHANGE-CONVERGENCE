"""Fail-closed, append-only paper entry ledger.

Only an AuthorizedPairEntry returned by the profitability authorization
pipeline can be booked. This module never sends orders or contacts exchanges.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .profitability import AuthorizedPairEntry


@dataclass(frozen=True, slots=True)
class PaperPosition:
    position_id: str
    symbol: str
    rich_venue: str
    entry_timestamp_ms: int
    authorization: AuthorizedPairEntry | None


class PaperLedger:
    """Append-only ledger for authorized paired paper entries.

    The ledger is deliberately unable to accept a raw PairEntry, a scalar
    expected-PnL estimate, or an unvalidated forecast. It accepts only the
    authorization object created after freshness, full-friction and
    out-of-sample forecast checks have passed.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._positions: dict[str, PaperPosition] = {}
        self._entry_ids: set[str] = set()
        self._load()

    @property
    def open_positions(self) -> tuple[PaperPosition, ...]:
        return tuple(self._positions.values())

    def book_entry(
        self,
        *,
        position_id: str,
        symbol: str,
        entry_timestamp_ms: int,
        authorization: AuthorizedPairEntry,
    ) -> PaperPosition:
        """Persist a paper entry only when its complete authorization is valid."""
        if not position_id.strip() or not symbol.strip():
            raise ValueError("position_id and symbol are required")
        if entry_timestamp_ms <= 0:
            raise ValueError("entry_timestamp_ms must be positive")
        if not isinstance(authorization, AuthorizedPairEntry):
            raise TypeError("paper entries require an AuthorizedPairEntry")
        self._validate_authorization(authorization)
        if position_id in self._entry_ids:
            raise ValueError(f"duplicate paper position id: {position_id}")
        if self._positions:
            raise ValueError("only one underlying spread may be open at a time")

        event = self._entry_event(
            position_id=position_id,
            symbol=symbol,
            entry_timestamp_ms=entry_timestamp_ms,
            authorization=authorization,
        )
        payload = (json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode()
        # One O_APPEND write prevents a concurrent writer from overwriting an
        # existing event. fsync makes a successful return durable on disk.
        fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            written = os.write(fd, payload)
            if written != len(payload):
                raise OSError("incomplete paper-ledger append")
            os.fsync(fd)
        finally:
            os.close(fd)

        position = PaperPosition(
            position_id=position_id,
            symbol=symbol,
            rich_venue=authorization.pair_entry.rich_venue,
            entry_timestamp_ms=entry_timestamp_ms,
            authorization=authorization,
        )
        self._positions[position_id] = position
        self._entry_ids.add(position_id)
        return position

    @staticmethod
    def _validate_authorization(authorization: AuthorizedPairEntry) -> None:
        forecast = authorization.forecast
        frictions = authorization.frictions
        decision = authorization.decision
        if not forecast.out_of_sample_validated:
            raise ValueError("blocked: forecast is not out-of-sample validated")
        if decision.approved is not True:
            raise ValueError("blocked: profitability decision is not approved")
        if decision.expected_gross_pnl_usdt != forecast.expected_gross_pnl_usdt:
            raise ValueError("blocked: decision gross PnL does not match forecast")
        if decision.net_frictions_usdt != frictions.net_frictions_usdt:
            raise ValueError("blocked: decision frictions do not match friction ledger")
        expected_net = forecast.expected_gross_pnl_usdt - frictions.net_frictions_usdt
        if decision.expected_net_pnl_usdt != expected_net:
            raise ValueError("blocked: expected net PnL does not reconcile")
        if expected_net <= decision.minimum_net_profit_usdt:
            raise ValueError("blocked: expected net profit does not clear minimum hurdle")

    @staticmethod
    def _entry_event(
        *,
        position_id: str,
        symbol: str,
        entry_timestamp_ms: int,
        authorization: AuthorizedPairEntry,
    ) -> dict[str, Any]:
        pair = authorization.pair_entry
        forecast = authorization.forecast
        friction = authorization.frictions
        decision = authorization.decision

        def dec(value: Decimal) -> str:
            return str(value)

        def fill_record(fill: Any) -> dict[str, str]:
            return {
                "side": fill.side.value,
                "quantity_base": dec(fill.quantity_base),
                "notional_usdt": dec(fill.notional_usdt),
                "average_price": dec(fill.average_price),
            }

        return {
            "event": "paper_entry",
            "position_id": position_id,
            "symbol": symbol,
            "timestamp_ms": entry_timestamp_ms,
            "rich_venue": pair.rich_venue,
            "entry_fills": {
                "rich_leg": fill_record(pair.rich_fill),
                "cheap_leg": fill_record(pair.cheap_fill),
            },
            "forecast": {
                "horizon": forecast.horizon,
                "model_id": forecast.model_id,
                "holdout_id": forecast.holdout_id,
                "calibration_observation_count": forecast.calibration_observation_count,
                "validation_evidence": {
                    "report_sha256": forecast.validation_evidence.report_sha256,
                    "training_data_end_ms": forecast.validation_evidence.training_data_end_ms,
                    "holdout_start_ms": forecast.validation_evidence.holdout_start_ms,
                    "holdout_end_ms": forecast.validation_evidence.holdout_end_ms,
                    "validated_at_ms": forecast.validation_evidence.validated_at_ms,
                    "holdout_observation_count": forecast.validation_evidence.holdout_observation_count,
                    "probability_calibration_error": dec(forecast.validation_evidence.probability_calibration_error),
                    "maximum_calibration_error": dec(forecast.validation_evidence.maximum_calibration_error),
                },
                "scenarios": [
                    {
                        "name": item.name,
                        "probability": dec(item.probability),
                        "gross_pnl_usdt": dec(item.gross_pnl_usdt),
                    }
                    for item in forecast.scenarios
                ],
            },
            "frictions_usdt": {
                "entry_fees": dec(friction.entry_fees_usdt),
                "exit_fees": dec(friction.exit_fees_usdt),
                "entry_slippage": dec(friction.entry_slippage_usdt),
                "exit_slippage": dec(friction.exit_slippage_usdt),
                "funding_cash_flow": dec(friction.funding_cash_flow_usdt),
                "transfer_fees": dec(friction.transfer_fees_usdt),
                "capital_opportunity_cost": dec(friction.capital_opportunity_cost_usdt),
                "execution_delay": dec(friction.execution_delay_cost_usdt),
                "capital_lockup": dec(friction.capital_lockup_cost_usdt),
                "cancel_replace": dec(friction.cancel_replace_costs_usdt),
                "legging_risk_reserve": dec(friction.legging_risk_reserve_usdt),
                "emergency_exit_reserve": dec(friction.emergency_exit_reserve_usdt),
                "model_uncertainty_reserve": dec(friction.model_uncertainty_reserve_usdt),
                "other_costs": dec(friction.other_costs_usdt),
                "total_before_funding": dec(friction.costs_before_funding_usdt),
                "net_frictions": dec(friction.net_frictions_usdt),
            },
            "profitability": {
                "expected_gross_pnl_usdt": dec(decision.expected_gross_pnl_usdt),
                "expected_net_pnl_usdt": dec(decision.expected_net_pnl_usdt),
                "minimum_net_profit_usdt": dec(decision.minimum_net_profit_usdt),
                "approved": decision.approved,
                "reason": decision.reason,
            },
        }

    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"corrupt paper ledger at line {line_number}"
                    ) from exc
                if event.get("event") != "paper_entry":
                    raise ValueError(f"unknown paper ledger event at line {line_number}")
                position_id = event.get("position_id")
                if not isinstance(position_id, str) or not position_id:
                    raise ValueError(f"missing position id at line {line_number}")
                if position_id in self._entry_ids:
                    raise ValueError(f"duplicate position id in ledger: {position_id}")
                self._entry_ids.add(position_id)
                self._positions[position_id] = PaperPosition(
                    position_id=position_id,
                    symbol=str(event["symbol"]),
                    rich_venue=str(event["rich_venue"]),
                    entry_timestamp_ms=int(event["timestamp_ms"]),
                    authorization=None,  # Historical audit event; not re-authorizable.
                )
