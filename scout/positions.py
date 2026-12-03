"""Exit monitoring for open trades in the journal (scout/journal.py).
This only reads quotes: nothing here talks to a broker."""
from __future__ import annotations

from datetime import date, datetime

from . import exits
from .clock import age_minutes, now_ny, today_ny
from .config import Rules


def check_position(pos: dict, provider, rules: Rules, max_age_minutes: float,
                   today: date | None = None, now: datetime | None = None) -> tuple[str, str, float | None]:
    """Quote every leg and run the exit rules. No fresh quote -> NOT MONITORED."""
    today = today or today_ny()
    now = now or now_ny()
    exp = date.fromisoformat(pos["expiration"])
    value = 0.0
    fresh = True
    for leg in pos["legs"]:
        try:
            q = provider.option_quote(leg["symbol"])
        except Exception:
            q = None
        mid = q.fair_mid() if q else None
        age = age_minutes(q.updated, now) if q else None
        if mid is None or age is None or age > max_age_minutes:
            fresh = False
            break
        # long option: value = mid; credit spread: cost to close = short mid - long mid
        credit = pos["strategy"].endswith("credit_spread") or pos["strategy"].startswith("short_")
        value += mid if (leg["action"] == "BUY") != credit else -mid
    current = round(value, 2) if fresh else None
    status, detail = exits.evaluate(pos["strategy"], pos["entry"], exp, current, today, rules, fresh)
    return status, detail, current
