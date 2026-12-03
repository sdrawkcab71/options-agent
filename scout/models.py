"""Plain data objects shared by providers, analysis and the UI."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import Any


@dataclass
class OptionContract:
    symbol: str            # OCC symbol, e.g. SPY261218C00740000
    underlying: str
    side: str              # "call" | "put"
    strike: float
    expiration: date
    bid: float | None
    ask: float | None
    mid: float | None
    open_interest: int | None
    volume: int | None
    delta: float | None    # puts are negative
    iv: float | None       # annualised decimal (0.16 = 16%)
    updated: datetime | None
    underlying_price: float | None = None

    def spread_pct_of_mid(self) -> float | None:
        if self.bid is None or self.ask is None or self.bid <= 0 or self.ask <= 0:
            return None
        mid = (self.bid + self.ask) / 2
        if mid <= 0:
            return None
        return (self.ask - self.bid) / mid * 100.0

    def fair_mid(self) -> float | None:
        if self.bid is not None and self.ask is not None and self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2
        return None


@dataclass
class Candles:
    dates: list[date]
    closes: list[float]


@dataclass
class PriceQuote:
    price: float
    updated: datetime


@dataclass
class VixReading:
    value: float
    as_of: datetime
    source: str


@dataclass
class FetchStats:
    requests: int = 0
    credits: int = 0
    credits_remaining: int | None = None
    credits_limit: int | None = None


@dataclass
class Idea:
    key: str
    strategy: str              # "long_call" | "long_put" | "put_credit_spread" | "call_credit_spread"
    underlying: str
    side: str
    expiration: date
    dte: int
    legs: list[dict[str, Any]]
    limit_price: float         # debit for longs, credit for spreads (per share)
    contracts: int
    max_loss: float            # dollars, whole position
    target_price: float        # option (or spread) price that triggers take-profit
    stop_price: float          # option (or spread) price that triggers stop
    time_exit_date: date
    delta: float | None
    iv_to_realized: float | None
    spread_pct: float | None
    open_interest: int | None
    volume: int | None
    score: float
    why: list[str]
    order_text: str
    quote_time: datetime | None
    tradable: bool = True      # False in watchlist mode
    underlying_price: float | None = None
    risk_budget_used: float = 0.0   # counts toward the total open risk cap
    strategy_label: str = ""
    asset_type: str = ""            # "ETF" | "Single stock"
    earnings: str = ""
    timing: list = field(default_factory=list)
    max_entry: float | None = None  # don't pay more than this (per share)
    max_profit: float | None = None # dollars, whole position; None = open-ended
    breakeven: float | None = None  # underlying price at expiry
    expected_move: float | None = None   # 1 s.d. underlying move to expiry ($)
    reward_risk: float | None = None
    score_parts: dict = field(default_factory=dict)    # each 0-1
    score_weights: dict = field(default_factory=dict)  # relative weights used
    market: dict = field(default_factory=dict)         # market & sector alignment
    news: list = field(default_factory=list)           # [{headline, url, published, source}]

    def to_json(self) -> dict:
        d = asdict(self)
        for k in ("expiration", "time_exit_date"):
            d[k] = d[k].isoformat()
        d["quote_time"] = self.quote_time.isoformat() if self.quote_time else None
        return d


@dataclass
class ScanResult:
    mode: str
    started: datetime
    finished: datetime | None = None
    ideas: list[Idea] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rejections: dict[str, int] = field(default_factory=dict)
    symbols: dict[str, dict] = field(default_factory=dict)
    vix: VixReading | None = None
    vix_regime: str | None = None
    data_as_of: datetime | None = None
    stats: FetchStats = field(default_factory=FetchStats)
    contracts_seen: int = 0
    market: dict = field(default_factory=dict)          # snapshot: tone, breadth, indices, sectors

    def to_json(self) -> dict:
        return {
            "mode": self.mode,
            "started": self.started.isoformat(),
            "finished": self.finished.isoformat() if self.finished else None,
            "ideas": [i.to_json() for i in self.ideas],
            "errors": self.errors,
            "notes": self.notes,
            "rejections": self.rejections,
            "symbols": self.symbols,
            "vix": None if not self.vix else {
                "value": self.vix.value, "as_of": self.vix.as_of.isoformat(), "source": self.vix.source},
            "vix_regime": self.vix_regime,
            "data_as_of": self.data_as_of.isoformat() if self.data_as_of else None,
            "stats": asdict(self.stats),
            "contracts_seen": self.contracts_seen,
            "market": self.market,
        }
