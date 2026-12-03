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


# ---- volatility toolkit -------------------------------------------------------

def pct_change(closes: list[float], days: int) -> float | None:
    if len(closes) < days + 1 or closes[-days - 1] <= 0:
        return None
    return closes[-1] / closes[-days - 1] - 1


def expected_move(price: float, vol: float, days: int) -> float:
    """One standard deviation price move over `days` calendar days."""
    return price * vol * math.sqrt(max(days, 0) / 365.0)


def extension(price: float, sma_fast: float, rv: float, window: int = 20) -> float | None:
    """Distance of price from SMA20 in units of the typical 20-day move. >2 = stretched."""
    if not sma_fast or not rv:
        return None
    typical = rv * math.sqrt(window / 252.0)
    return (price / sma_fast - 1) / typical if typical > 0 else None


def atm_iv_by_expiry(contracts) -> dict:
    """Implied vol of the contract closest to 0.50 delta for each expiration."""
    best: dict = {}
    for c in contracts:
        if c.iv is None or c.delta is None or c.iv <= 0:
            continue
        d = abs(abs(c.delta) - 0.5)
        if c.expiration not in best or d < best[c.expiration][0]:
            best[c.expiration] = (d, c.iv)
    return {exp: v[1] for exp, v in sorted(best.items())}


def event_flags(atm_ivs: dict, today, ratio: float = 1.35) -> dict:
    """Flag expirations that probably include an event (earnings etc.).

    Uses forward volatility between consecutive expirations: if the vol implied for
    the window (previous expiry, this expiry] is much higher than the calmest
    level on the curve, something is priced into that window, and every later
    expiry carries it too. Returns {expiration: True/False}.
    """
    exps = sorted(atm_ivs)
    if not exps:
        return {}
    base = min(atm_ivs.values())
    flags, flagged, prev_t, prev_var = {}, False, 0.0, 0.0
    for e in exps:
        t = max((e - today).days, 1) / 365.0
        var = atm_ivs[e] ** 2 * t
        fwd = math.sqrt(max(var - prev_var, 0.0) / (t - prev_t)) if t > prev_t else atm_ivs[e]
        if fwd > base * ratio:
            flagged = True
        flags[e] = flagged
        prev_t, prev_var = t, var
    return flags
