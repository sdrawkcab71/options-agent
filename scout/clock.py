"""Time helpers. All market logic runs in America/New_York.

On Windows, zoneinfo needs the `tzdata` package (pip install tzdata).
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception as exc:  # pragma: no cover - only hit on Windows without tzdata
    raise SystemExit(
        "Time zone data missing. On Windows run:  py -m pip install tzdata\n"
        f"(details: {exc})"
    )

OPEN = time(9, 30)
CLOSE = time(16, 0)


def now_ny() -> datetime:
    return datetime.now(timezone.utc).astimezone(NY)


def today_ny() -> date:
    return now_ny().date()


def from_epoch(ts: float | int | None) -> datetime | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), timezone.utc).astimezone(NY)


def days_to_expiry(expiration: date, today: date) -> int:
    return (expiration - today).days


def is_regular_session(dt: datetime, holiday_or_closed: bool = False) -> bool:
    """Weekday 9:30-16:00 ET. `holiday_or_closed` comes from the market-status API when available."""
    if holiday_or_closed:
        return False
    local = dt.astimezone(NY)
    if local.weekday() >= 5:
        return False
    return OPEN <= local.time() < CLOSE


def age_minutes(then: datetime | None, now: datetime) -> float | None:
    if then is None:
        return None
    return (now - then).total_seconds() / 60.0
