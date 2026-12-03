from datetime import date, datetime, timedelta

from scout.clock import NY
from scout.config import Rules
from scout.models import OptionContract

NOW = datetime(2026, 12, 3, 11, 0, tzinfo=NY)   # a Thursday, market open
TODAY = NOW.date()


def contract(**kw) -> OptionContract:
    base = dict(
        symbol="SPY270108C00600000", underlying="SPY", side="call", strike=600.0,
        expiration=TODAY + timedelta(days=30), bid=4.95, ask=5.05, mid=5.0,
        open_interest=5000, volume=1000, delta=0.45, iv=0.16,
        updated=NOW - timedelta(minutes=2), underlying_price=595.0,
    )
    base.update(kw)
    return OptionContract(**base)


def rules(**kw) -> Rules:
    r = Rules()
    for k, v in kw.items():
        setattr(r, k, v)
    return r
