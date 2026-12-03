"""Market Data (api.marketdata.app) adapter, standard library only.

Checked against the docs on 2026-12-03:
- Auth: `Authorization: Bearer <token>`; token from MARKETDATA_TOKEN only.
- 200 and 203 are both success (203 = served from their cache). 204 = no cached data.
- Responses are parallel arrays: {"s":"ok","optionSymbol":[...],"bid":[...],...}.
- Credits: header X-Api-Ratelimit-Consumed per request; option chains cost
  1 credit per contract returned with prices. Remaining/limit headers too.
- Free and trial plans get only the last fully-closed session ("historical");
  asking for mode=live returns 402. Options roll to historical at 9:30 ET next day.
- Real-time underlying price: /v1/stocks/prices/ (paid plans).
- There is no VIX/index endpoint in the current docs -> VIX comes from Cboe.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from ..clock import NY, from_epoch
from ..models import Candles, FetchStats, OptionContract, PriceQuote
from .base import DataError

BASE = "https://api.marketdata.app"
USER_AGENT = "options-scout/1.0"
TIMEOUT = 20

_STATUS_HELP = {
    401: "401 Unauthorized: MARKETDATA_TOKEN is missing or invalid.",
    402: "402 Payment Required: your Market Data plan does not include this data/mode.",
    403: ("403 Forbidden: Market Data allows one IP at a time; your IP changed. "
          "Wait 5 minutes and retry."),
    429: "429: Market Data credit limit or concurrency limit reached. Resets 9:30 AM ET.",
}


def token_from_env() -> str | None:
    tok = os.environ.get("MARKETDATA_TOKEN", "").strip()
    return tok or None


class MarketDataProvider:
    name = "Market Data (api.marketdata.app)"
    synthetic = False

    def __init__(self, token: str | None, opener=None):
        if not token:
            raise DataError("MARKETDATA_TOKEN environment variable is not set.")
        self._token = token
        self._open = opener or urllib.request.urlopen
        self.stats = FetchStats()
        self._status_cache: dict[date, bool | None] = {}
        self._earnings_cache: dict[tuple[str, date], object] = {}
        self._earnings_blocked = False     # set after a 402: plan has no earnings data
        self._news_cache: dict[str, tuple[float, list]] = {}
        self._news_blocked: str | None = None
        self._lock = threading.Lock()

    def __repr__(self) -> str:  # never show the token
        return "MarketDataProvider(token=***)"

    def begin_scan(self) -> None:
        self.stats = FetchStats()

    # ---- HTTP ----------------------------------------------------------
    def _get(self, path: str, params: dict | None = None) -> dict | None:
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        })
        with self._lock:
            self.stats.requests += 1
        try:
            resp = self._open(req, timeout=TIMEOUT)
            status = resp.status
            headers = resp.headers
            body = resp.read()
        except urllib.error.HTTPError as e:
            status, headers = e.code, e.headers
            body = e.read() if hasattr(e, "read") else b""
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise DataError(f"Network error reaching Market Data: {e}") from None
        self._track(headers)
        if status in (200, 203):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                raise DataError(f"Market Data returned invalid JSON for {path}") from None
            if data.get("s") == "ok":
                return data
            if data.get("s") == "no_data":
                return None
            raise DataError(f"Market Data error for {path}: {data.get('errmsg', 'unknown')}")
        if status == 204:
            return None
        if status == 404:
            return None  # "no data for symbol/period"
        if status in _STATUS_HELP:
            raise DataError(f"{_STATUS_HELP[status]} [{path}]")
        try:
            errmsg = json.loads(body or b"{}").get("errmsg")
        except ValueError:
            errmsg = None
        raise DataError(f"HTTP {status} from Market Data{' (' + errmsg + ')' if errmsg else ''} [{path}]")

    def _track(self, headers) -> None:
        if headers is None:
            return
        def _int(name):
            v = headers.get(name)
            try:
                return int(v) if v is not None else None
            except ValueError:
                return None
        consumed = _int("X-Api-Ratelimit-Consumed")
        rem, lim = _int("X-Api-Ratelimit-Remaining"), _int("X-Api-Ratelimit-Limit")
        with self._lock:
            if consumed:
                self.stats.credits += consumed
            if rem is not None:
                self.stats.credits_remaining = rem if self.stats.credits_remaining is None \
                    else min(rem, self.stats.credits_remaining)
            if lim is not None:
                self.stats.credits_limit = lim

    # ---- Endpoints -------------------------------------------------------
    def daily_candles(self, symbol: str, countback: int) -> Candles:
        d = self._get(f"/v1/stocks/candles/D/{urllib.parse.quote(symbol)}/", {"countback": countback})
        if not d or not d.get("c"):
            raise DataError(f"No daily candles for {symbol}")
        dates = [from_epoch(t).date() for t in d["t"]]
        return Candles(dates=dates, closes=[float(x) for x in d["c"]])

    def price(self, symbol: str) -> PriceQuote:
        d = self._get(f"/v1/stocks/prices/{urllib.parse.quote(symbol)}/")
        if not d or not d.get("mid"):
            raise DataError(f"No price for {symbol}")
        upd = from_epoch(d["updated"][0]) if d.get("updated") else None
        if d["mid"][0] is None or upd is None:
            raise DataError(f"Incomplete price for {symbol}")
        return PriceQuote(price=float(d["mid"][0]), updated=upd)

    def chain(self, symbol: str, side: str, dte_targets: list[int],
              delta_range: tuple[float, float]) -> list[OptionContract]:
        params = {
            "side": side,
            "dte": ",".join(str(int(x)) for x in dte_targets),
            "delta": f"{delta_range[0]:.2f}-{delta_range[1]:.2f}",
        }
        d = self._get(f"/v1/options/chain/{urllib.parse.quote(symbol)}/", params)
        return parse_chain(d) if d else []

    def option_quote(self, occ_symbol: str) -> OptionContract | None:
        d = self._get(f"/v1/options/quotes/{urllib.parse.quote(occ_symbol)}/")
        rows = parse_chain(d) if d else []
        return rows[0] if rows else None

    def earnings(self, symbol: str, today: date):
        """Next earnings report date, or None if none is scheduled within ~3 years.
        Returns the string "unknown" when the plan has no earnings data (402: premium
        endpoint; on trials only AAPL works) or the lookup fails."""
        key = (symbol, today)
        if key in self._earnings_cache:
            return self._earnings_cache[key]
        if self._earnings_blocked:
            return "unknown"
        try:
            d = self._get(f"/v1/stocks/earnings/{urllib.parse.quote(symbol)}/")
        except DataError as e:
            if "402" in str(e):
                self._earnings_blocked = symbol != "AAPL"
            return "unknown"
        result = None
        if d and d.get("reportDate"):
            dates = sorted(from_epoch(t).date() for t in d["reportDate"] if t)
            upcoming = [x for x in dates if x >= today]
            result = upcoming[0] if upcoming else None
        self._earnings_cache[key] = result
        return result

    def news(self, symbol: str, items: int, lookback_days: int, today: date) -> list[dict]:
        """Recent headlines (beta endpoint, 1 credit per call). Cached 30 minutes per symbol."""
        with self._lock:
            hit = self._news_cache.get(symbol)
        if hit and time.monotonic() - hit[0] < 1800:
            return hit[1][:items]
        if self._news_blocked:
            raise DataError(self._news_blocked)
        try:
            d = self._get(f"/v1/stocks/news/{urllib.parse.quote(symbol)}/", {"countback": max(items, 3)})
        except DataError as e:
            if "402" in str(e):
                self._news_blocked = "news is not included in your Market Data plan (402)"
            raise
        out = parse_news(d, today - timedelta(days=lookback_days)) if d else []
        with self._lock:
            self._news_cache[symbol] = (time.monotonic(), out)
        return out[:items]

    def market_open(self, day: date) -> bool | None:
        if day in self._status_cache:
            return self._status_cache[day]
        try:
            d = self._get("/v1/markets/status/", {"date": day.isoformat()})
        except DataError:
            return None
        val = None
        if d and d.get("status"):
            val = d["status"][-1] == "open"
        self._status_cache[day] = val
        return val


def parse_chain(d: dict) -> list[OptionContract]:
    """Turn Market Data's parallel arrays into OptionContract rows."""
    syms = d.get("optionSymbol") or []
    out = []

    def col(name, i):
        arr = d.get(name)
        if not arr or i >= len(arr):
            return None
        return arr[i]

    for i, sym in enumerate(syms):
        exp_ts = col("expiration", i)
        if exp_ts is None:
            continue
        side = col("side", i)
        if side is None:
            side = "call" if "C" in sym[-9:-8] else "put"
        out.append(OptionContract(
            symbol=sym,
            underlying=col("underlying", i) or "",
            side=side,
            strike=float(col("strike", i)),
            expiration=from_epoch(exp_ts).astimezone(NY).date(),
            bid=_f(col("bid", i)),
            ask=_f(col("ask", i)),
            mid=_f(col("mid", i)),
            open_interest=_i(col("openInterest", i)),
            volume=_i(col("volume", i)),
            delta=_f(col("delta", i)),
            iv=_f(col("iv", i)),
            updated=from_epoch(col("updated", i)),
            underlying_price=_f(col("underlyingPrice", i)),
        ))
    return out


def parse_news(d: dict, since: date) -> list[dict]:
    """Market Data news arrays -> [{headline, url, published, source}], newest first.
    Only http(s) links are kept; text is shown as plain text in the page."""
    heads = d.get("headline") or []
    srcs = d.get("source") or []
    pubs = d.get("publicationDate") or []
    out = []
    for i, h in enumerate(heads):
        if not h:
            continue
        url = str(srcs[i]) if i < len(srcs) and srcs[i] else ""
        if not url.lower().startswith(("https://", "http://")):
            url = ""
        try:
            when = from_epoch(int(float(pubs[i]))) if i < len(pubs) and pubs[i] not in (None, "") else None
        except (TypeError, ValueError):
            when = None
        if when is not None and when.date() < since:
            continue
        out.append({"headline": str(h)[:300], "url": url,
                    "published": when.isoformat() if when else None,
                    "source": urllib.parse.urlparse(url).netloc.removeprefix("www.") if url else ""})
    out.sort(key=lambda n: n["published"] or "", reverse=True)
    return out


def _f(x):
    return None if x is None else float(x)


def _i(x):
    return None if x is None else int(x)
