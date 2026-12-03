"""Trend, realized volatility and VIX regime."""
from __future__ import annotations

import math


def sma(values: list[float], n: int) -> float | None:
    if n <= 0 or len(values) < n:
        return None
    return sum(values[-n:]) / n


def realized_vol(closes: list[float], days: int = 20) -> float | None:
    """Annualised close-to-close volatility from the last `days` log returns."""
    if len(closes) < days + 1:
        return None
    window = closes[-(days + 1):]
    if any(c <= 0 for c in window):
        return None
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252)


def direction(price: float | None, sma_fast: float | None, sma_slow: float | None) -> str | None:
    """'call' if price > fast > slow, 'put' if price < fast < slow, else None."""
    if price is None or sma_fast is None or sma_slow is None:
        return None
    if price > sma_fast > sma_slow:
        return "call"
    if price < sma_fast < sma_slow:
        return "put"
    return None


def vix_regime(vix: float | None, low: float = 15.0, high: float = 25.0) -> str | None:
    if vix is None:
        return None
    if vix < low:
        return "low"
    if vix <= high:
        return "normal"
    return "high"
