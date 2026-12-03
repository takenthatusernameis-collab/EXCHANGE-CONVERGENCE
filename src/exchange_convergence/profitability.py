"""Conservative pre-trade profitability gate for paired paper trades.

Forecast gross PnL is expressed mark-to-mid, before fees and execution shortfall.
All cost components are explicit so an omitted friction cannot be hidden in a
single optimistic net-return estimate.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from collections.abc import Sequence

from .execution import BookFill, PairEntry
from .models import Exchange, OrderBook, OrderSide, ZERO


@dataclass(frozen=True, slots=True)
class FillCostInput:
    """One modeled fill and its synchronized mid-price/fee benchmark."""

    fill: BookFill
    reference_mid: Decimal
    fee_rate: Decimal

    def __post_init__(self) -> None:
        if not self.reference_mid.is_finite() or self.reference_mid <= ZERO:
            raise ValueError("reference_mid must be finite and positive")
        if not self.fee_rate.is_finite() or self.fee_rate < ZERO:
            raise ValueError("fee_rate must be finite and non-negative")
        if (
            not self.fill.quantity_base.is_finite()
            or self.fill.quantity_base <= ZERO
            or not self.fill.notional_usdt.is_finite()
            or self.fill.notional_usdt <= ZERO
            or not self.fill.average_price.is_finite()
            or self.fill.average_price <= ZERO
        ):
            raise ValueError("fill quantities, notional and price must be finite and positive")



@dataclass(frozen=True, slots=True)
class ForecastScenario:
    """One mutually exclusive horizon outcome, before execution frictions."""

    name: str
    probability: Decimal
    gross_pnl_usdt: Decimal

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("forecast scenario name cannot be empty")
        if (
            not self.probability.is_finite()
            or self.probability < ZERO
            or self.probability > Decimal("1")
        ):
            raise ValueError("scenario probability must be between zero and one")
        if not self.gross_pnl_usdt.is_finite():
            raise ValueError("scenario gross PnL must be finite")


@dataclass(frozen=True, slots=True)
class ForecastValidationEvidence:
    """Auditable chronological holdout evidence required for forecast authorization."""

    holdout_id: str
    report_sha256: str
    training_data_end_ms: int
    holdout_start_ms: int
    holdout_end_ms: int
    validated_at_ms: int
    holdout_observation_count: int
    probability_calibration_error: Decimal
    maximum_calibration_error: Decimal

    def __post_init__(self) -> None:
        if not self.holdout_id.strip():
            raise ValueError("validation evidence requires a holdout_id")
        digest = self.report_sha256.lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("validation report must have a valid SHA-256 digest")
        if min(
            self.training_data_end_ms,
            self.holdout_start_ms,
            self.holdout_end_ms,
            self.validated_at_ms,
        ) <= 0:
            raise ValueError("validation timestamps must be positive")
        if self.holdout_start_ms <= self.training_data_end_ms:
            raise ValueError("holdout must begin strictly after the training data cutoff")
        if self.holdout_end_ms < self.holdout_start_ms:
            raise ValueError("holdout end must not precede holdout start")
        if self.validated_at_ms < self.holdout_end_ms:
            raise ValueError("validation cannot predate the end of its holdout")
        if self.holdout_observation_count <= 0:
            raise ValueError("holdout observation count must be positive")
        if (
            not self.probability_calibration_error.is_finite()
            or not self.maximum_calibration_error.is_finite()
            or self.probability_calibration_error < ZERO
            or self.maximum_calibration_error < ZERO
            or self.maximum_calibration_error > Decimal("1")
            or self.probability_calibration_error > self.maximum_calibration_error
        ):
            raise ValueError("forecast calibration error exceeds its allowed maximum")


@dataclass(frozen=True, slots=True)
class ConvergenceForecast:
    """Out-of-sample-validated probability-weighted gross PnL forecast."""

    horizon: str
    model_id: str
    holdout_id: str
    out_of_sample_validated: bool
    calibration_observation_count: int
    validation_evidence: ForecastValidationEvidence
    scenarios: tuple[ForecastScenario, ...]

    def __post_init__(self) -> None:
        if self.horizon not in {"1h", "4h", "12h", "24h", "3d", "7d"}:
            raise ValueError("forecast horizon must be one of the configured research horizons")
        if not self.model_id.strip() or not self.holdout_id.strip():
            raise ValueError("model_id and holdout_id are required for forecast auditability")
        if not self.out_of_sample_validated:
            raise ValueError("uncalibrated or unvalidated forecasts cannot authorize trades")
        if self.calibration_observation_count <= 0:
            raise ValueError("calibration_observation_count must be positive")
        if self.validation_evidence.holdout_id != self.holdout_id:
            raise ValueError("validation evidence holdout_id does not match forecast")
        if self.validation_evidence.holdout_observation_count != self.calibration_observation_count:
            raise ValueError("validation evidence observation count does not match forecast")
        if len(self.scenarios) < 2:
            raise ValueError("at least two outcome scenarios are required")
        if not any(s.gross_pnl_usdt > ZERO for s in self.scenarios):
            raise ValueError("forecast must include a profitable convergence outcome")
        if not any(s.gross_pnl_usdt < ZERO for s in self.scenarios):
            raise ValueError("forecast must include an adverse-loss outcome")
        probability_sum = sum((s.probability for s in self.scenarios), ZERO)
        if abs(probability_sum - Decimal("1")) > Decimal("0.00000001"):
            raise ValueError("mutually exclusive scenario probabilities must sum to one")

    @property
    def expected_gross_pnl_usdt(self) -> Decimal:
        return sum(
            (scenario.probability * scenario.gross_pnl_usdt for scenario in self.scenarios),
            ZERO,
        )


@dataclass(frozen=True, slots=True)
class TradeFriction:
    """Complete round-trip friction budget; funding cash flow is signed.

    Every field is required at construction time. Use Decimal("0") only when
    the corresponding cost has been measured or explicitly ruled out.
    """

    entry_fees_usdt: Decimal
    exit_fees_usdt: Decimal
    entry_slippage_usdt: Decimal
    exit_slippage_usdt: Decimal
    funding_cash_flow_usdt: Decimal
    transfer_fees_usdt: Decimal
    capital_opportunity_cost_usdt: Decimal
    execution_delay_cost_usdt: Decimal
    capital_lockup_cost_usdt: Decimal
    cancel_replace_costs_usdt: Decimal
    legging_risk_reserve_usdt: Decimal
    emergency_exit_reserve_usdt: Decimal
    model_uncertainty_reserve_usdt: Decimal
    other_costs_usdt: Decimal

    def __post_init__(self) -> None:
        cost_fields = (
            "entry_fees_usdt",
            "exit_fees_usdt",
            "entry_slippage_usdt",
            "exit_slippage_usdt",
            "transfer_fees_usdt",
            "capital_opportunity_cost_usdt",
            "execution_delay_cost_usdt",
            "capital_lockup_cost_usdt",
            "cancel_replace_costs_usdt",
            "legging_risk_reserve_usdt",
            "emergency_exit_reserve_usdt",
            "model_uncertainty_reserve_usdt",
            "other_costs_usdt",
        )
        for name in cost_fields:
            value = getattr(self, name)
            if not value.is_finite() or value < ZERO:
                raise ValueError(f"{name} must be finite and non-negative")
        if not self.funding_cash_flow_usdt.is_finite():
            raise ValueError("funding_cash_flow_usdt must be finite")

    @property
    def costs_before_funding_usdt(self) -> Decimal:
        return sum(
            (
                self.entry_fees_usdt,
                self.exit_fees_usdt,
                self.entry_slippage_usdt,
                self.exit_slippage_usdt,
                self.transfer_fees_usdt,
                self.capital_opportunity_cost_usdt,
                self.execution_delay_cost_usdt,
                self.capital_lockup_cost_usdt,
                self.cancel_replace_costs_usdt,
                self.legging_risk_reserve_usdt,
                self.emergency_exit_reserve_usdt,
                self.model_uncertainty_reserve_usdt,
                self.other_costs_usdt,
            ),
            ZERO,
        )

    @property
    def net_frictions_usdt(self) -> Decimal:
        """Costs less expected funding receipts (or plus expected funding debits)."""
        return self.costs_before_funding_usdt - self.funding_cash_flow_usdt


@dataclass(frozen=True, slots=True)
class ProfitabilityDecision:
    approved: bool
    expected_gross_pnl_usdt: Decimal
    costs_before_funding_usdt: Decimal
    funding_cash_flow_usdt: Decimal
    net_frictions_usdt: Decimal
    expected_net_pnl_usdt: Decimal
    minimum_net_profit_usdt: Decimal
    reason: str


def execution_shortfall_vs_mid(fill: BookFill, reference_mid: Decimal) -> Decimal:
    """Adverse execution cost versus mid; price improvement is not credited."""
    if not reference_mid.is_finite() or reference_mid <= ZERO:
        raise ValueError("reference_mid must be finite and positive")
    if fill.side is OrderSide.BUY:
        raw_shortfall = fill.quantity_base * (fill.average_price - reference_mid)
    else:
        raw_shortfall = fill.quantity_base * (reference_mid - fill.average_price)
    return max(ZERO, raw_shortfall)


def build_trade_friction(
    *,
    entry_fills: Sequence[FillCostInput],
    exit_fills: Sequence[FillCostInput],
    funding_cash_flow_usdt: Decimal,
    transfer_fees_usdt: Decimal,
    capital_opportunity_cost_usdt: Decimal,
    execution_delay_cost_usdt: Decimal,
    capital_lockup_cost_usdt: Decimal,
    cancel_replace_costs_usdt: Decimal,
    legging_risk_reserve_usdt: Decimal,
    emergency_exit_reserve_usdt: Decimal,
    model_uncertainty_reserve_usdt: Decimal,
    other_costs_usdt: Decimal,
) -> TradeFriction:
    """Build a full two-leg round-trip friction budget from modeled fills.

    Entry/exit slippage is measured from each venue's mid to its fill VWAP.
    Do not add a separate bid/ask or depth-impact estimate on top of these
    shortfalls: those effects are already represented in the fill VWAP.
    """
    if len(entry_fills) != 2 or len(exit_fills) != 2:
        raise ValueError("exactly two entry fills and two exit fills are required")
    for leg_index, (entry, exit_fill) in enumerate(zip(entry_fills, exit_fills, strict=True)):
        if entry.fill.quantity_base != exit_fill.fill.quantity_base:
            raise ValueError(
                f"entry and exit base quantities must match for leg {leg_index}"
            )
        if entry.fill.side is exit_fill.fill.side:
            raise ValueError(
                f"exit side must reverse the entry side for leg {leg_index}"
            )

    entry_fees = sum(
        (item.fill.notional_usdt * item.fee_rate for item in entry_fills), ZERO
    )
    exit_fees = sum(
        (item.fill.notional_usdt * item.fee_rate for item in exit_fills), ZERO
    )
    entry_slippage = sum(
        (execution_shortfall_vs_mid(item.fill, item.reference_mid) for item in entry_fills),
        ZERO,
    )
    exit_slippage = sum(
        (execution_shortfall_vs_mid(item.fill, item.reference_mid) for item in exit_fills),
        ZERO,
    )
    return TradeFriction(
        entry_fees_usdt=entry_fees,
        exit_fees_usdt=exit_fees,
        entry_slippage_usdt=entry_slippage,
        exit_slippage_usdt=exit_slippage,
        funding_cash_flow_usdt=funding_cash_flow_usdt,
        transfer_fees_usdt=transfer_fees_usdt,
        capital_opportunity_cost_usdt=capital_opportunity_cost_usdt,
        execution_delay_cost_usdt=execution_delay_cost_usdt,
        capital_lockup_cost_usdt=capital_lockup_cost_usdt,
        cancel_replace_costs_usdt=cancel_replace_costs_usdt,
        legging_risk_reserve_usdt=legging_risk_reserve_usdt,
        emergency_exit_reserve_usdt=emergency_exit_reserve_usdt,
        model_uncertainty_reserve_usdt=model_uncertainty_reserve_usdt,
        other_costs_usdt=other_costs_usdt,
    )


def evaluate_profitability(
    *,
    expected_gross_pnl_usdt: Decimal,
    frictions: TradeFriction,
    minimum_net_profit_usdt: Decimal,
) -> ProfitabilityDecision:
    """Fail closed unless probability-weighted forecast profit clears every cost.

    expected_gross_pnl_usdt must be the model's probability-weighted,
    mark-to-mid gross PnL for the selected holding horizon—not the full spread
    closing target or an unweighted best-case convergence scenario.
    """
    if not expected_gross_pnl_usdt.is_finite():
        raise ValueError("expected_gross_pnl_usdt must be finite")
    if not minimum_net_profit_usdt.is_finite() or minimum_net_profit_usdt < ZERO:
        raise ValueError("minimum_net_profit_usdt must be finite and non-negative")

    net_frictions = frictions.net_frictions_usdt
    expected_net = expected_gross_pnl_usdt - net_frictions
    approved = expected_net > minimum_net_profit_usdt
    if approved:
        reason = "expected net profit clears all modeled frictions and the minimum hurdle"
    elif expected_gross_pnl_usdt <= net_frictions:
        reason = "blocked: forecast gross profit does not cover cumulative net frictions"
    else:
        reason = "blocked: expected net profit does not clear the minimum profit hurdle"
    return ProfitabilityDecision(
        approved=approved,
        expected_gross_pnl_usdt=expected_gross_pnl_usdt,
        costs_before_funding_usdt=frictions.costs_before_funding_usdt,
        funding_cash_flow_usdt=frictions.funding_cash_flow_usdt,
        net_frictions_usdt=net_frictions,
        expected_net_pnl_usdt=expected_net,
        minimum_net_profit_usdt=minimum_net_profit_usdt,
        reason=reason,
    )


def require_profitable_trade(
    *,
    expected_gross_pnl_usdt: Decimal,
    frictions: TradeFriction,
    minimum_net_profit_usdt: Decimal,
) -> ProfitabilityDecision:
    """Return the approved decision or raise before any paper fill is booked."""
    decision = evaluate_profitability(
        expected_gross_pnl_usdt=expected_gross_pnl_usdt,
        frictions=frictions,
        minimum_net_profit_usdt=minimum_net_profit_usdt,
    )
    if not decision.approved:
        raise ValueError(
            f"{decision.reason}; "
            f"expected_gross_pnl_usdt={decision.expected_gross_pnl_usdt}; "
            f"net_frictions_usdt={decision.net_frictions_usdt}; "
            f"expected_net_pnl_usdt={decision.expected_net_pnl_usdt}; "
            f"minimum_net_profit_usdt={decision.minimum_net_profit_usdt}"
        )
    return decision


def require_profitable_pair_trade(
    *,
    bitget_book: OrderBook,
    mexc_book: OrderBook,
    now_ms: int,
    expected_gross_pnl_usdt: Decimal,
    frictions: TradeFriction,
    minimum_net_profit_usdt: Decimal,
    bitget_clock_offset_ms: int,
    mexc_clock_offset_ms: int,
    bitget_clock_uncertainty_ms: int = 0,
    mexc_clock_uncertainty_ms: int = 0,
    max_book_age_ms: int = 15_000,
    max_pair_timestamp_skew_ms: int = 10_000,
) -> ProfitabilityDecision:
    """Fail closed on stale/unsynchronized books before applying the profit gate.

    Clock offsets are local-minus-exchange offsets from the latest public clock
    calibration. The helper is intended to be called immediately before a
    simulated entry/exit is booked.
    """
    if (
        now_ms <= 0
        or max_book_age_ms < 0
        or max_pair_timestamp_skew_ms < 0
        or bitget_clock_uncertainty_ms < 0
        or mexc_clock_uncertainty_ms < 0
    ):
        raise ValueError("execution clock, calibration uncertainty and freshness limits must be valid")
    if bitget_book.exchange is not Exchange.BITGET:
        raise ValueError("bitget_book must contain a Bitget order book")
    if mexc_book.exchange is not Exchange.MEXC:
        raise ValueError("mexc_book must contain a MEXC order book")
    for label, book in (("Bitget", bitget_book), ("MEXC", mexc_book)):
        book.validate(max_age_ms=max_book_age_ms)
        receipt_age_ms = now_ms - book.received_timestamp_ms
        if receipt_age_ms > max_book_age_ms:
            raise ValueError(
                f"blocked: {label} book receipt age {receipt_age_ms}ms "
                f"exceeds {max_book_age_ms}ms"
            )
        if receipt_age_ms < -1_000:
            raise ValueError(f"blocked: {label} book receipt timestamp is in the future")

    bitget_corrected_ts = bitget_book.exchange_timestamp_ms + bitget_clock_offset_ms
    mexc_corrected_ts = mexc_book.exchange_timestamp_ms + mexc_clock_offset_ms
    measured_pair_skew_ms = abs(bitget_corrected_ts - mexc_corrected_ts)
    pair_skew_ms = (
        measured_pair_skew_ms
        + bitget_clock_uncertainty_ms
        + mexc_clock_uncertainty_ms
    )
    if pair_skew_ms > max_pair_timestamp_skew_ms:
        raise ValueError(
            f"blocked: corrected pair timestamp skew plus calibration uncertainty "
            f"{pair_skew_ms}ms (measured={measured_pair_skew_ms}ms, "
            f"Bitget uncertainty={bitget_clock_uncertainty_ms}ms, "
            f"MEXC uncertainty={mexc_clock_uncertainty_ms}ms) "
            f"exceeds {max_pair_timestamp_skew_ms}ms"
        )
    return require_profitable_trade(
        expected_gross_pnl_usdt=expected_gross_pnl_usdt,
        frictions=frictions,
        minimum_net_profit_usdt=minimum_net_profit_usdt,
    )



def validate_pair_execution_books(
    *,
    bitget_book: OrderBook,
    mexc_book: OrderBook,
    now_ms: int,
    bitget_clock_offset_ms: int,
    mexc_clock_offset_ms: int,
    bitget_clock_uncertainty_ms: int = 0,
    mexc_clock_uncertainty_ms: int = 0,
    max_book_age_ms: int = 15_000,
    max_pair_timestamp_skew_ms: int = 10_000,
) -> None:
    """Validate current paired-book freshness and calibrated clock alignment."""
    if (
        now_ms <= 0
        or max_book_age_ms < 0
        or max_pair_timestamp_skew_ms < 0
        or bitget_clock_uncertainty_ms < 0
        or mexc_clock_uncertainty_ms < 0
    ):
        raise ValueError("execution clock, calibration uncertainty and freshness limits must be valid")
    if bitget_book.exchange is not Exchange.BITGET:
        raise ValueError("bitget_book must contain a Bitget order book")
    if mexc_book.exchange is not Exchange.MEXC:
        raise ValueError("mexc_book must contain a MEXC order book")
    for label, book in (("Bitget", bitget_book), ("MEXC", mexc_book)):
        book.validate(max_age_ms=max_book_age_ms)
        receipt_age_ms = now_ms - book.received_timestamp_ms
        if receipt_age_ms > max_book_age_ms:
            raise ValueError(
                f"blocked: {label} book receipt age {receipt_age_ms}ms "
                f"exceeds {max_book_age_ms}ms"
            )
        if receipt_age_ms < -1_000:
            raise ValueError(f"blocked: {label} book receipt timestamp is in the future")

    bitget_corrected_ts = bitget_book.exchange_timestamp_ms + bitget_clock_offset_ms
    mexc_corrected_ts = mexc_book.exchange_timestamp_ms + mexc_clock_offset_ms
    measured_pair_skew_ms = abs(bitget_corrected_ts - mexc_corrected_ts)
    pair_skew_ms = (
        measured_pair_skew_ms
        + bitget_clock_uncertainty_ms
        + mexc_clock_uncertainty_ms
    )
    if pair_skew_ms > max_pair_timestamp_skew_ms:
        raise ValueError(
            f"blocked: corrected pair timestamp skew plus calibration uncertainty "
            f"{pair_skew_ms}ms (measured={measured_pair_skew_ms}ms, "
            f"Bitget uncertainty={bitget_clock_uncertainty_ms}ms, "
            f"MEXC uncertainty={mexc_clock_uncertainty_ms}ms) "
            f"exceeds {max_pair_timestamp_skew_ms}ms"
        )


@dataclass(frozen=True, slots=True)
class AuthorizedPairEntry:
    """Execution-ready paired paper entry with optional forecast/profit analysis."""

    pair_entry: PairEntry
    forecast: ConvergenceForecast | None
    frictions: TradeFriction
    decision: ProfitabilityDecision | None
    entry_fills: tuple[FillCostInput, ...] = ()
    exit_fills: tuple[FillCostInput, ...] = ()
    authorization_mode: str = "forecast_profitability_gated"


def authorize_pair_entry(
    *,
    pair_entry: PairEntry,
    bitget_book: OrderBook,
    mexc_book: OrderBook,
    entry_fills: Sequence[FillCostInput],
    exit_fills: Sequence[FillCostInput],
    funding_cash_flow_usdt: Decimal,
    transfer_fees_usdt: Decimal,
    capital_opportunity_cost_usdt: Decimal,
    execution_delay_cost_usdt: Decimal,
    capital_lockup_cost_usdt: Decimal,
    cancel_replace_costs_usdt: Decimal,
    legging_risk_reserve_usdt: Decimal,
    emergency_exit_reserve_usdt: Decimal,
    model_uncertainty_reserve_usdt: Decimal,
    other_costs_usdt: Decimal,
    now_ms: int,
    bitget_clock_offset_ms: int,
    mexc_clock_offset_ms: int,
    forecast: ConvergenceForecast,
    minimum_net_profit_usdt: Decimal,
    bitget_clock_uncertainty_ms: int = 0,
    mexc_clock_uncertainty_ms: int = 0,
) -> AuthorizedPairEntry:
    """Authorize a modeled entry only after a complete two-leg round-trip check.

    entry_fills must be ordered rich leg then cheap leg and must be the exact
    fills represented by pair_entry. exit_fills use the same leg order and
    must close the same base quantities. This function returns no authorized
    entry when any freshness, accounting or profitability condition fails.
    """
    if len(entry_fills) != 2 or len(exit_fills) != 2:
        raise ValueError("exactly two entry fills and two exit fills are required")
    if (entry_fills[0].fill, entry_fills[1].fill) != (
        pair_entry.rich_fill,
        pair_entry.cheap_fill,
    ):
        raise ValueError("entry cost inputs must match the modeled pair entry fills")
    if pair_entry.rich_venue not in {"bitget", "mexc"}:
        raise ValueError("pair entry has an unsupported rich venue")
    if (
        pair_entry.rich_leg_side is not OrderSide.SELL
        or pair_entry.cheap_leg_side is not OrderSide.BUY
    ):
        raise ValueError("pair entry must short the rich leg and buy the cheap leg")

    rich_book = bitget_book if pair_entry.rich_venue == "bitget" else mexc_book
    cheap_book = mexc_book if pair_entry.rich_venue == "bitget" else bitget_book
    if rich_book.exchange.value != pair_entry.rich_venue:
        raise ValueError("rich venue does not match the paired order books")
    if entry_fills[0].reference_mid != rich_book.mid_price:
        raise ValueError("rich-leg entry reference must use its venue mid")
    if entry_fills[1].reference_mid != cheap_book.mid_price:
        raise ValueError("cheap-leg entry reference must use its venue mid")

    frictions = build_trade_friction(
        entry_fills=entry_fills,
        exit_fills=exit_fills,
        funding_cash_flow_usdt=funding_cash_flow_usdt,
        transfer_fees_usdt=transfer_fees_usdt,
        capital_opportunity_cost_usdt=capital_opportunity_cost_usdt,
        execution_delay_cost_usdt=execution_delay_cost_usdt,
        capital_lockup_cost_usdt=capital_lockup_cost_usdt,
        cancel_replace_costs_usdt=cancel_replace_costs_usdt,
        legging_risk_reserve_usdt=legging_risk_reserve_usdt,
        emergency_exit_reserve_usdt=emergency_exit_reserve_usdt,
        model_uncertainty_reserve_usdt=model_uncertainty_reserve_usdt,
        other_costs_usdt=other_costs_usdt,
    )
    decision = require_profitable_pair_trade(
        bitget_book=bitget_book,
        mexc_book=mexc_book,
        now_ms=now_ms,
        bitget_clock_offset_ms=bitget_clock_offset_ms,
        mexc_clock_offset_ms=mexc_clock_offset_ms,
        bitget_clock_uncertainty_ms=bitget_clock_uncertainty_ms,
        mexc_clock_uncertainty_ms=mexc_clock_uncertainty_ms,
        expected_gross_pnl_usdt=forecast.expected_gross_pnl_usdt,
        frictions=frictions,
        minimum_net_profit_usdt=minimum_net_profit_usdt,
    )
    return AuthorizedPairEntry(
        pair_entry=pair_entry,
        forecast=forecast,
        frictions=frictions,
        decision=decision,
        entry_fills=tuple(entry_fills),
        exit_fills=tuple(exit_fills),
    )
