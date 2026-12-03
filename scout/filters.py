"""Contract filters. Each contract is rejected by the FIRST rule it fails,
so the rejection counts add up to the number of contracts examined."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime

from .clock import age_minutes, days_to_expiry
from .config import Rules
from .models import OptionContract

# Display names, in the order they are applied.
F_SIDE = "wrong side for trend"
F_DTE = "days to expiry"
F_DELTA = "delta range"
F_NO_QUOTE = "no bid/ask"
F_AGE = "quote too old"
F_OI = "open interest"
F_VOL = "volume"
F_SPREAD = "bid/ask spread"
F_IVRV = "IV / realized vol"
F_SIZE = "too expensive for risk budget"
F_SYMBOL_CAP = "per-symbol cap"
F_TOTAL_RISK = "total open risk cap"
F_TOP_N = "outside top ideas"
F_HELD = "already entered (logged)"
F_EVENT = "earnings/event before expiry"
F_RICH = "premium too rich (IV / realized)"
F_NO_SPREAD = "no spread with enough reward/risk"
F_BUDGET = "credit budget reached"
F_NO_WING = "no $-wide long leg"
F_CREDIT = "credit too small"

EPS = 1e-9  # boundary values (e.g. exactly 8.0%) count as passing


def check_base(c: OptionContract, rules: Rules, want_side: str, today: date, now: datetime,
               max_age_minutes: float) -> str | None:
    """Side, DTE, delta and liquidity for the bought leg (IV/realized is judged per structure)."""
    if c.side != want_side:
        return F_SIDE
    dte = days_to_expiry(c.expiration, today)
    if not (rules.min_dte <= dte <= rules.max_dte):
        return F_DTE
    if c.delta is None or not (rules.min_delta - EPS <= abs(c.delta) <= rules.max_delta + EPS):
        return F_DELTA
    return _liquidity(c, rules, now, max_age_minutes)


def liquid(c: OptionContract, rules: Rules, now: datetime, max_age_minutes: float) -> bool:
    return _liquidity(c, rules, now, max_age_minutes) is None


def check_long(c: OptionContract, rules: Rules, want_side: str, today: date, now: datetime,
               rv: float | None, max_age_minutes: float) -> str | None:
    """Return the name of the first failing filter, or None if the contract passes."""
    if c.side != want_side:
        return F_SIDE
    dte = days_to_expiry(c.expiration, today)
    if not (rules.min_dte <= dte <= rules.max_dte):
        return F_DTE
    if c.delta is None or not (rules.min_delta - EPS <= abs(c.delta) <= rules.max_delta + EPS):
        return F_DELTA
    return _liquidity(c, rules, now, max_age_minutes) or _ivrv(c, rules, rv)


def _liquidity(c: OptionContract, rules: Rules, now: datetime, max_age_minutes: float) -> str | None:
    if c.fair_mid() is None:
        return F_NO_QUOTE
    age = age_minutes(c.updated, now)
    if age is None or age > max_age_minutes:
        return F_AGE
    if c.open_interest is None or c.open_interest < rules.min_open_interest:
        return F_OI
    if c.volume is None or c.volume < rules.min_volume:
        return F_VOL
    sp = c.spread_pct_of_mid()
    if sp is None or sp > rules.max_spread_pct_of_mid + EPS:
        return F_SPREAD
    return None


def _ivrv(c: OptionContract, rules: Rules, rv: float | None) -> str | None:
    if c.iv is None or rv is None or rv <= 0:
        return F_IVRV
    if c.iv / rv > rules.max_iv_to_realized + EPS:
        return F_IVRV
    return None


def filter_long(contracts: list[OptionContract], rules: Rules, want_side: str, today: date,
                now: datetime, rv: float | None, max_age_minutes: float,
                counts: Counter) -> list[OptionContract]:
    passed = []
    for c in contracts:
        reason = check_long(c, rules, want_side, today, now, rv, max_age_minutes)
        if reason:
            counts[reason] += 1
        else:
            passed.append(c)
    return passed


def check_credit_short_leg(c: OptionContract, rules: Rules, want_side: str, today: date,
                           now: datetime, max_age_minutes: float) -> str | None:
    cs = rules.credit_spreads
    if c.side != want_side:
        return F_SIDE
    dte = days_to_expiry(c.expiration, today)
    if not (cs.min_dte <= dte <= cs.max_dte):
        return F_DTE
    if c.delta is None or not (cs.short_delta_min <= abs(c.delta) <= cs.short_delta_max):
        return F_DELTA
    return _liquidity(c, rules, now, max_age_minutes)


def check_credit_long_leg(c: OptionContract, rules: Rules, now: datetime,
                          max_age_minutes: float) -> str | None:
    """Wing (bought) leg must still be quotable and recent; OI/volume rules apply too."""
    return _liquidity(c, rules, now, max_age_minutes)
