"""VIX from Cboe's public files (Market Data has no VIX endpoint).

- Intraday: delayed quote JSON (about 15 min delayed). UNTESTED from a home PC:
  from the build sandbox it was blocked by a Cloudflare bot check.
- Daily: VIX_History.csv (DATE,OPEN,HIGH,LOW,CLOSE). Tested: works, updated after the close.

If neither works, the scanner gets no VIX and makes no recommendations.
"""
from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request
from datetime import datetime, time

from ..clock import NY
from ..models import VixReading
from .base import DataError

INTRADAY_URL = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/_VIX.json"
HISTORY_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
USER_AGENT = "options-scout/1.0"


class CboeVix:
    name = "Cboe"

    def __init__(self, opener=None):
        self._open = opener or urllib.request.urlopen

    def _fetch(self, url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with self._open(req, timeout=15) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise DataError(f"VIX fetch failed ({url.rsplit('/', 1)[-1]}): {e}") from None

    def vix(self, want_intraday: bool) -> VixReading:
        errors = []
        if want_intraday:
            try:
                return parse_intraday(self._fetch(INTRADAY_URL))
            except DataError as e:
                errors.append(str(e))
        try:
            return parse_history(self._fetch(HISTORY_URL))
        except DataError as e:
            errors.append(str(e))
        raise DataError("; ".join(errors))


def parse_intraday(raw: bytes) -> VixReading:
    try:
        d = json.loads(raw)
        data = d["data"]
        value = float(data["current_price"])
        stamp = data.get("last_trade_time") or d.get("timestamp")
        as_of = _parse_ny(stamp)
    except (ValueError, KeyError, TypeError) as e:
        raise DataError(f"Unexpected Cboe VIX quote format ({e})") from None
    if value <= 0:
        raise DataError("Cboe VIX quote was not positive")
    return VixReading(value=value, as_of=as_of, source="Cboe delayed quote")


def parse_history(raw: bytes) -> VixReading:
    try:
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        last = rows[-1]
        day = datetime.strptime(last["DATE"], "%m/%d/%Y").date()
        value = float(last["CLOSE"])
    except (ValueError, KeyError, IndexError, UnicodeDecodeError) as e:
        raise DataError(f"Unexpected Cboe VIX history format ({e})") from None
    as_of = datetime.combine(day, time(16, 15), NY)
    return VixReading(value=value, as_of=as_of, source="Cboe daily close")


def _parse_ny(stamp: str) -> datetime:
    s = stamp.replace("T", " ").split(".")[0]
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=NY)
