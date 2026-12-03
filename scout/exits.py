"""Exit levels and exit checks for logged positions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .config import Rules

HOLD = "HOLD"
TARGET = "TARGET"
STOP = "STOP"
TIME_EXIT = "TIME EXIT"
NOT_MONITORED = "NOT MONITORED"


@dataclass
class LongExitLevels:
    target: float
    stop: float
    time_exit_date: date


def long_levels(entry: float, expiration: date, rules: Rules) -> LongExitLevels:
    return LongExitLevels(
        target=round(entry * (1 + rules.target_pct / 100.0), 2),
        stop=round(entry * (1 - rules.stop_pct / 100.0), 2),
        time_exit_date=expiration - timedelta(days=rules.time_exit_dte),
    )


def credit_levels(credit: float, expiration: date, rules: Rules) -> LongExitLevels:
    """For a credit spread the 'price' is the cost to close the spread.
    Target: spread worth (1 - take_profit%) of credit. Stop: loss = stop% of credit."""
    cs = rules.credit_spreads
    return LongExitLevels(
        target=round(credit * (1 - cs.take_profit_pct_of_credit / 100.0), 2),
        stop=round(credit * (1 + cs.stop_loss_pct_of_credit / 100.0), 2),
        time_exit_date=expiration - timedelta(days=cs.time_exit_dte),
    )


def evaluate(strategy: str, entry: float, expiration: date, current: float | None,
             today: date, rules: Rules, quote_fresh: bool) -> tuple[str, str]:
    """Return (status, explanation). `current` is the option mid (long) or the
    cost to close the spread (credit). Time exit is checked even without a quote."""
    is_credit = strategy.endswith("credit_spread") or strategy.startswith("short_")
    lv = credit_levels(entry, expiration, rules) if is_credit else long_levels(entry, expiration, rules)
    if today >= lv.time_exit_date:
        return TIME_EXIT, f"close by rule: {lv.time_exit_date.isoformat()} reached"
    if current is None or not quote_fresh:
        return NOT_MONITORED, "no fresh quote; check the position in Fidelity yourself"
    if is_credit:
        if current <= lv.target:
            return TARGET, f"spread {current:.2f} <= target {lv.target:.2f}"
        if current >= lv.stop:
            return STOP, f"spread {current:.2f} >= stop {lv.stop:.2f}"
    else:
        if current >= lv.target:
            return TARGET, f"option {current:.2f} >= target {lv.target:.2f}"
        if current <= lv.stop:
            return STOP, f"option {current:.2f} <= stop {lv.stop:.2f}"
    return HOLD, f"now {current:.2f}; target {lv.target:.2f}, stop {lv.stop:.2f}"
