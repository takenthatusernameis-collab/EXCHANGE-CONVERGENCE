"""Central paper-only capital and position-sizing policy.

These values are simulation assumptions. They do not configure, fund, or
interact with either exchange account.
"""
from decimal import Decimal

PAPER_CAPITAL_USDT = Decimal("100")
PAPER_MARGIN_PER_VENUE_USDT = PAPER_CAPITAL_USDT / Decimal("2")
PAPER_LEVERAGE = Decimal("2")
PAIR_MARGIN_LOSS_LIMIT_PCT = Decimal("20")
PER_LEG_EMERGENCY_MARGIN_LOSS_LIMIT_PCT = Decimal("50")
TARGET_NOTIONAL_USDT = PAPER_MARGIN_PER_VENUE_USDT * PAPER_LEVERAGE

# Candidate forecast scenario P&L fields are normalized to this notional.
FORECAST_SCENARIO_NOTIONAL_USDT = Decimal("10")
