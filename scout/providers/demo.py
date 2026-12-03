"""SYNTHETIC demo data. Nothing here is a real market price.

Prices follow a seeded random walk with a built-in trend per symbol; options are
priced with Black-Scholes, and bid/ask, open interest, volume and quote ages are
randomised so that some contracts fail each filter. Each scan nudges prices a
little so alerts can fire.
"""
from __future__ import annotations

import math
import random
import threading
import zlib
from datetime import date, datetime, timedelta

from ..clock import NY, now_ny
from ..models import Candles, FetchStats, OptionContract, PriceQuote, VixReading

# base price, daily drift, daily vol (all synthetic)
_PROFILES = {
    "SPY": (600.0, 0.0010, 0.006),
    "QQQ": (520.0, -0.0012, 0.007),
    "IWM": (230.0, 0.0013, 0.007),
}
_DEFAULT = (100.0, 0.0, 0.008)


def _profile(symbol: str) -> tuple[float, float, float]:
    """Synthetic price/drift/vol for any symbol (stable per symbol)."""
    if symbol in _PROFILES:
        return _PROFILES[symbol]
    rng = random.Random(zlib.crc32(symbol.encode()))
    base = rng.choice([12, 25, 40, 60, 90, 130, 180, 240, 320, 450])
    drift = rng.choice([-0.0025, -0.0015, 0.0, 0.0005, 0.0015, 0.0025])
    vol = rng.uniform(0.008, 0.026)
    return float(base), drift, vol


def _event_days(symbol: str) -> int | None:
    """Some synthetic stocks get an 'earnings' date inside the scan window."""
    if symbol in _PROFILES or len(symbol) <= 2:
        return None
    rng = random.Random(zlib.crc32(symbol.encode()) + 99)
    return rng.choice([None, None, None, 9, 18, 26, 33, 60])


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price_delta(spot: float, strike: float, t_years: float, iv: float, side: str,
                   r: float = 0.04) -> tuple[float, float]:
    t = max(t_years, 1e-6)
    d1 = (math.log(spot / strike) + (r + iv * iv / 2) * t) / (iv * math.sqrt(t))
    d2 = d1 - iv * math.sqrt(t)
    if side == "call":
        return spot * _ncdf(d1) - strike * math.exp(-r * t) * _ncdf(d2), _ncdf(d1)
    return strike * math.exp(-r * t) * _ncdf(-d2) - spot * _ncdf(-d1), _ncdf(d1) - 1


def occ_symbol(root: str, exp: date, side: str, strike: float) -> str:
    return f"{root}{exp:%y%m%d}{'C' if side == 'call' else 'P'}{int(round(strike * 1000)):08d}"


def parse_occ(sym: str) -> tuple[str, date, str, float]:
    root = sym[:-15]
    exp = datetime.strptime(sym[-15:-9], "%y%m%d").date()
    side = "call" if sym[-9] == "C" else "put"
    return root, exp, side, int(sym[-8:]) / 1000.0


class DemoProvider:
    name = "SYNTHETIC demo data"
    synthetic = True

    def __init__(self, seed: int = 7):
        self.seed = seed
        self.stats = FetchStats()
        self.scan_no = 0
        self._nudge: dict[str, float] = {}
        self._history: dict[str, Candles] = {}
        self._lock = threading.RLock()

    def begin_scan(self) -> None:
        self.stats = FetchStats()
        self.scan_no += 1
        rng = random.Random(self.seed * 1000 + self.scan_no)
        for sym in list(dict.fromkeys(list(_PROFILES) + list(self._nudge))):
            # mostly small moves; occasionally > 1% so the move alert can be seen
            step = rng.gauss(0, 0.004) + (rng.choice([-1, 1]) * 0.012 if rng.random() < 0.15 else 0)
            self._nudge[sym] = self._nudge.get(sym, 0.0) + step

    def _count(self, credits: int = 1) -> None:
        with self._lock:
            self.stats.requests += 1
            self.stats.credits += credits

    def daily_candles(self, symbol: str, countback: int) -> Candles:
        self._count()
        with self._lock:
            return self._candles(symbol, countback)

    def _candles(self, symbol: str, countback: int) -> Candles:
        if symbol not in self._history:
            base, drift, vol = _profile(symbol)
            rng = random.Random(zlib.crc32(symbol.encode()) + self.seed)
            n = max(countback, 80)
            closes = [base]
            for _ in range(n - 1):
                closes.append(closes[-1] * math.exp(drift + rng.gauss(0, vol)))
            today = now_ny().date()
            days, d = [], today - timedelta(days=1)
            while len(days) < n:
                if d.weekday() < 5:
                    days.append(d)
                d -= timedelta(days=1)
            self._history[symbol] = Candles(dates=list(reversed(days)), closes=closes)
        c = self._history[symbol]
        return Candles(dates=c.dates[-countback:], closes=c.closes[-countback:])

    def _spot(self, symbol: str) -> float:
        last = self.daily_candles(symbol, 80).closes[-1]
        with self._lock:
            self.stats.requests -= 1
            self.stats.credits -= 1
            self._nudge.setdefault(symbol, 0.0)
        base, drift, _ = _profile(symbol)
        return last * math.exp(drift + self._nudge.get(symbol, 0.0))

    def price(self, symbol: str) -> PriceQuote:
        self._count()
        return PriceQuote(price=round(self._spot(symbol), 2), updated=now_ny())

    def _realized(self, symbol: str) -> float:
        return _profile(symbol)[2] * math.sqrt(252)

    def _contract(self, root: str, exp: date, side: str, strike: float, spot: float,
                  now: datetime) -> OptionContract:
        sym = occ_symbol(root, exp, side, strike)
        rng = random.Random(zlib.crc32(sym.encode()) + self.seed)
        t = max((exp - now.date()).days, 0) / 365.0
        moneyness = math.log(strike / spot)
        skew = -0.6 * moneyness if side == "put" else -0.3 * moneyness
        iv = max(0.05, self._realized(root) * rng.uniform(0.85, 1.45) + skew)
        ev = _event_days(root)
        if ev is not None and (exp - now.date()).days >= ev:
            days = max((exp - now.date()).days, 1)
            iv = math.sqrt(iv * iv + 0.08 ** 2 * 365 / days)   # ~8% earnings move priced in
        theo, delta = bs_price_delta(spot, strike, t, iv, side)
        theo = max(theo, 0.01)
        spread_pct = rng.choice([0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.10, 0.14])
        half = max(0.01, theo * spread_pct / 2)
        bid, ask = round(max(0.01, theo - half), 2), round(theo + half, 2)
        stale = rng.random() < 0.12
        age = rng.uniform(25, 90) if stale else rng.uniform(0, 4)
        return OptionContract(
            symbol=sym, underlying=root, side=side, strike=strike, expiration=exp,
            bid=bid, ask=ask, mid=round((bid + ask) / 2, 3),
            open_interest=int(rng.choice([150, 400, 800, 2500, 6000, 15000])),
            volume=int(rng.choice([30, 80, 150, 600, 2000, 7000])),
            delta=round(delta, 4), iv=round(iv, 4),
            updated=now - timedelta(minutes=age), underlying_price=round(spot, 2),
        )

    def chain(self, symbol: str, side: str, dte_targets: list[int],
              delta_range: tuple[float, float]) -> list[OptionContract]:
        now = now_ny()
        spot = self._spot(symbol)
        out = []
        for target in sorted(set(dte_targets)):
            exp = now.date() + timedelta(days=target)
            exp += timedelta(days=(4 - exp.weekday()) % 7)  # next Friday
            step = 1.0 if spot > 50 else 0.5
            k = math.floor(spot * 0.90 / step) * step
            while k <= spot * 1.10:
                c = self._contract(symbol, exp, side, round(k, 2), spot, now)
                if c.delta is not None and delta_range[0] <= abs(c.delta) <= delta_range[1]:
                    out.append(c)
                k += step
        self._count(max(1, len(out)))
        return out

    def option_quote(self, occ: str) -> OptionContract | None:
        self._count()
        root, exp, side, strike = parse_occ(occ)
        now = now_ny()
        return self._contract(root, exp, side, strike, self._spot(root), now)

    def market_open(self, day: date) -> bool | None:
        return None

    def earnings(self, symbol: str, today: date):
        ev = _event_days(symbol)
        return None if ev is None else today + timedelta(days=ev)

    def news(self, symbol: str, items: int, lookback_days: int, today: date) -> list[dict]:
        """Made-up headlines, clearly labelled, with no links."""
        self._count()
        rng = random.Random(f"{self.seed}-{symbol}")
        topics = ["options volume picks up", "analyst note on guidance", "sector peers move",
                  "trading update", "conference appearance scheduled", "price target change"]
        now = now_ny()
        out = []
        for k, topic in enumerate(rng.sample(topics, min(items, 3))):
            when = now - timedelta(hours=6 + 20 * k + rng.randint(0, 5))
            out.append({"headline": f"[SYNTHETIC] {symbol}: {topic}", "url": "",
                        "published": when.isoformat(), "source": "demo"})
        return out

    # demo VIX lives here too so it shares the scan nudges
    def vix(self, want_intraday: bool) -> VixReading:
        rng = random.Random(self.seed + self.scan_no * 31)
        value = 17.0 + rng.uniform(-3.5, 3.5)
        return VixReading(value=round(value, 2), as_of=now_ny(), source="SYNTHETIC")


__all__ = ["DemoProvider", "bs_price_delta", "occ_symbol", "parse_occ", "NY"]
