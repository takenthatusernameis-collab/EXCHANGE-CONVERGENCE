"""Spread signals; signal prices are kept separate from executable trade prices."""

from __future__ import annotations

import math
from collections.abc import Sequence

from .models import OrderBook


def signed_log_mid_spread_pct(bitget: OrderBook, mexc: OrderBook) -> float:
    """100*ln(Bitget mid / MEXC mid); positive means Bitget is richer."""
    b = float(bitget.mid_price)
    m = float(mexc.mid_price)
    if not (math.isfinite(b) and math.isfinite(m) and b > 0 and m > 0):
        raise ValueError("mid prices must be finite and positive")
    return 100.0 * math.log(b / m)


def rolling_zscore(values: Sequence[float], *, min_observations: int = 10) -> float:
    """Population z-score of the last observation against prior observations.

    The final value is excluded from its own reference mean/standard deviation.
    The caller is responsible for ensuring the sequence contains no future data.
    """
    if len(values) < min_observations + 1:
        raise ValueError("insufficient observations for rolling z-score")
    sample = values[:-1]
    if any(not math.isfinite(x) for x in values):
        raise ValueError("spread series contains a non-finite value")
    mean = sum(sample) / len(sample)
    variance = sum((x - mean) ** 2 for x in sample) / len(sample)
    std = math.sqrt(variance)
    if std <= 0:
        raise ValueError("rolling spread standard deviation is zero")
    return (values[-1] - mean) / std


def historical_percentile(values: Sequence[float]) -> float:
    """Empirical percentile rank of the final spread versus all prior values."""
    if len(values) < 2:
        raise ValueError("at least two observations are required")
    if any(not math.isfinite(x) for x in values):
        raise ValueError("spread series contains a non-finite value")
    previous = values[:-1]
    current = values[-1]
    less = sum(x < current for x in previous)
    equal = sum(x == current for x in previous)
    return 100.0 * (less + 0.5 * equal) / len(previous)
