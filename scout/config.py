"""Load rules.toml into a plain, typed Rules object."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES = ROOT / "rules.toml"
DATA_DIR = ROOT / "scout_data"


@dataclass
class CreditSpreadRules:
    enabled: bool = False
    min_dte: int = 21
    max_dte: int = 45
    short_delta_min: float = 0.10
    short_delta_max: float = 0.20
    width: float = 5.0
    take_profit_pct_of_credit: float = 50.0
    stop_loss_pct_of_credit: float = 200.0
    time_exit_dte: int = 10


@dataclass
class Rules:
    symbols: list[str] = field(default_factory=lambda: ["SPY", "QQQ", "IWM"])
    max_ideas: int = 5
    max_per_symbol: int = 2

    account_size: float = 25000.0
    max_risk_per_trade_pct: float = 1.0
    max_total_open_risk_pct: float = 5.0
    risk_basis: str = "premium"

    sma_fast: int = 20
    sma_slow: int = 50

    min_dte: int = 14
    max_dte: int = 45
    min_delta: float = 0.35
    max_delta: float = 0.60
    max_iv_to_realized: float = 1.4
    realized_vol_days: int = 20

    min_open_interest: int = 500
    min_volume: int = 100
    max_spread_pct_of_mid: float = 8.0
    max_quote_age_minutes: float = 20.0

    target_pct: float = 50.0
    stop_pct: float = 35.0
    time_exit_dte: int = 7

    vix_low: float = 15.0
    vix_high: float = 25.0
    vix_no_new_longs_above: float = 30.0
    vix_max_age_minutes_live: float = 30.0

    underlying_move_pct: float = 1.0

    auto_scan_minutes: float = 15.0
    refresh_min_seconds: float = 30.0
    watchlist_max_age_days: float = 4.0

    chain_dte_targets: list[int] = field(default_factory=lambda: [21, 30, 40])
    chain_delta_range: list[float] = field(default_factory=lambda: [0.30, 0.65])
    candles_countback: int = 80

    credit_spreads: CreditSpreadRules = field(default_factory=CreditSpreadRules)

    @property
    def max_risk_per_trade(self) -> float:
        return self.account_size * self.max_risk_per_trade_pct / 100.0

    @property
    def max_total_open_risk(self) -> float:
        return self.account_size * self.max_total_open_risk_pct / 100.0


# (toml section, toml key) -> Rules attribute
_MAP = {
    ("universe", "symbols"): "symbols",
    ("universe", "max_ideas"): "max_ideas",
    ("universe", "max_per_symbol"): "max_per_symbol",
    ("account", "account_size"): "account_size",
    ("account", "max_risk_per_trade_pct"): "max_risk_per_trade_pct",
    ("account", "max_total_open_risk_pct"): "max_total_open_risk_pct",
    ("account", "risk_basis"): "risk_basis",
    ("direction", "sma_fast"): "sma_fast",
    ("direction", "sma_slow"): "sma_slow",
    ("long_options", "min_dte"): "min_dte",
    ("long_options", "max_dte"): "max_dte",
    ("long_options", "min_delta"): "min_delta",
    ("long_options", "max_delta"): "max_delta",
    ("long_options", "max_iv_to_realized"): "max_iv_to_realized",
    ("long_options", "realized_vol_days"): "realized_vol_days",
    ("liquidity", "min_open_interest"): "min_open_interest",
    ("liquidity", "min_volume"): "min_volume",
    ("liquidity", "max_spread_pct_of_mid"): "max_spread_pct_of_mid",
    ("liquidity", "max_quote_age_minutes"): "max_quote_age_minutes",
    ("exits", "target_pct"): "target_pct",
    ("exits", "stop_pct"): "stop_pct",
    ("exits", "time_exit_dte"): "time_exit_dte",
    ("vix", "low"): "vix_low",
    ("vix", "high"): "vix_high",
    ("vix", "no_new_longs_above"): "vix_no_new_longs_above",
    ("vix", "max_age_minutes_live"): "vix_max_age_minutes_live",
    ("alerts", "underlying_move_pct"): "underlying_move_pct",
    ("modes", "auto_scan_minutes"): "auto_scan_minutes",
    ("modes", "refresh_min_seconds"): "refresh_min_seconds",
    ("modes", "watchlist_max_age_days"): "watchlist_max_age_days",
    ("data", "chain_dte_targets"): "chain_dte_targets",
    ("data", "chain_delta_range"): "chain_delta_range",
    ("data", "candles_countback"): "candles_countback",
}


class RulesError(ValueError):
    pass


def rules_from_dict(raw: dict) -> Rules:
    rules = Rules()
    for (section, key), attr in _MAP.items():
        if section in raw and key in raw[section]:
            setattr(rules, attr, raw[section][key])
    cs_raw = raw.get("credit_spreads", {})
    cs = CreditSpreadRules()
    for f in fields(CreditSpreadRules):
        if f.name in cs_raw:
            setattr(cs, f.name, cs_raw[f.name])
    rules.credit_spreads = cs
    validate(rules)
    return rules


def load_rules(path: Path | str | None = None) -> Rules:
    p = Path(path) if path else DEFAULT_RULES
    with open(p, "rb") as fh:
        return rules_from_dict(tomllib.load(fh))


def validate(r: Rules) -> None:
    problems = []
    if not r.symbols:
        problems.append("symbols is empty")
    r.symbols = [s.strip().upper() for s in r.symbols]
    if not (0 < r.min_delta <= r.max_delta < 1):
        problems.append("delta range must satisfy 0 < min_delta <= max_delta < 1")
    if r.min_dte > r.max_dte or r.min_dte < 1:
        problems.append("dte range invalid (and 0DTE is never allowed)")
    if r.account_size <= 0:
        problems.append("account_size must be > 0")
    if r.risk_basis not in ("premium", "stop"):
        problems.append('risk_basis must be "premium" or "stop"')
    if not (0 < r.stop_pct < 100):
        problems.append("stop_pct must be between 0 and 100")
    if r.refresh_min_seconds < 30:
        problems.append("refresh_min_seconds cannot be below 30 (hard rule)")
    if r.sma_fast >= r.sma_slow:
        problems.append("sma_fast must be shorter than sma_slow")
    if r.max_per_symbol < 1 or r.max_ideas < 1:
        problems.append("max_ideas and max_per_symbol must be >= 1")
    r.max_ideas = min(r.max_ideas, 5)  # hard cap from the spec
    if problems:
        raise RulesError("rules.toml: " + "; ".join(problems))
