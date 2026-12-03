"""Load rules.toml into a plain, typed Rules object."""
from __future__ import annotations

import os
import re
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
    max_ideas: int = 10
    max_per_symbol: int = 1
    etfs: list[str] = field(default_factory=lambda: ["SPY", "QQQ", "IWM", "DIA"])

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
    max_extension: float = 2.0          # don't chase: price vs SMA20 in typical 20-day moves

    debit_spreads: bool = True
    prefer_spread_above_iv_rv: float = 1.15
    spread_max_iv_to_realized: float = 2.0
    spread_short_delta_min: float = 0.15
    spread_short_delta_max: float = 0.35
    min_reward_risk: float = 1.0

    avoid_earnings: bool = True
    event_forward_vol_ratio: float = 1.35

    max_chase_pct: float = 3.0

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
    max_credits_per_scan: int = 4000
    workers: int = 6

    # score weights (relative; normalised so they don't need to add up to 100)
    w_trend: float = 25.0
    w_vol_edge: float = 20.0
    w_payoff: float = 20.0
    w_liquidity: float = 15.0
    w_dte: float = 10.0
    w_delta: float = 10.0
    w_market: float = 0.0

    news_enabled: bool = True
    news_items: int = 3
    news_lookback_days: int = 7

    credit_spreads: CreditSpreadRules = field(default_factory=CreditSpreadRules)

    @property
    def score_weights(self) -> dict[str, float]:
        return {"trend": self.w_trend, "vol edge": self.w_vol_edge, "payoff": self.w_payoff,
                "liquidity": self.w_liquidity, "dte": self.w_dte, "delta": self.w_delta,
                "market": self.w_market}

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
    ("universe", "etfs"): "etfs",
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
    ("long_options", "max_extension"): "max_extension",
    ("debit_spreads", "enabled"): "debit_spreads",
    ("debit_spreads", "prefer_spread_above_iv_rv"): "prefer_spread_above_iv_rv",
    ("debit_spreads", "max_iv_to_realized"): "spread_max_iv_to_realized",
    ("debit_spreads", "short_delta_min"): "spread_short_delta_min",
    ("debit_spreads", "short_delta_max"): "spread_short_delta_max",
    ("debit_spreads", "min_reward_risk"): "min_reward_risk",
    ("events", "avoid_earnings"): "avoid_earnings",
    ("events", "forward_vol_ratio"): "event_forward_vol_ratio",
    ("entry", "max_chase_pct"): "max_chase_pct",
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
    ("data", "max_credits_per_scan"): "max_credits_per_scan",
    ("data", "workers"): "workers",
    ("scoring", "trend"): "w_trend",
    ("scoring", "vol_edge"): "w_vol_edge",
    ("scoring", "payoff"): "w_payoff",
    ("scoring", "liquidity"): "w_liquidity",
    ("scoring", "days_to_expiry"): "w_dte",
    ("scoring", "delta"): "w_delta",
    ("scoring", "market_alignment"): "w_market",
    ("news", "enabled"): "news_enabled",
    ("news", "items"): "news_items",
    ("news", "lookback_days"): "news_lookback_days",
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
    r.symbols = list(dict.fromkeys(str(s).strip().upper() for s in r.symbols))
    r.etfs = [str(s).strip().upper() for s in r.etfs]
    bad = [s for s in r.symbols + r.etfs if not _SYMBOL_RE.match(s)]
    if bad:
        problems.append(f"invalid symbol(s): {', '.join(bad)}")
    if not (0 < r.min_delta <= r.max_delta < 1):
        problems.append("delta range must satisfy 0 < min_delta <= max_delta < 1")
    if r.min_dte > r.max_dte or r.min_dte < 1:
        problems.append("dte range invalid (and 0DTE is never allowed)")
    if r.account_size <= 0:
        problems.append("account_size must be > 0")
    for name in ("max_risk_per_trade_pct", "max_total_open_risk_pct"):
        if not (0 < getattr(r, name) <= 100):
            problems.append(f"{name} must be between 0 and 100")
    if r.risk_basis not in ("premium", "stop"):
        problems.append('risk_basis must be "premium" or "stop"')
    if r.target_pct <= 0:
        problems.append("target_pct must be > 0")
    if not (0 < r.stop_pct < 100):
        problems.append("stop_pct must be between 0 and 100")
    if r.time_exit_dte < 0:
        problems.append("time_exit_dte must be >= 0")
    if r.refresh_min_seconds < 30:
        problems.append("refresh_min_seconds cannot be below 30 (hard rule)")
    if r.auto_scan_minutes < 1:
        problems.append("auto_scan_minutes must be >= 1")
    if not (0 < r.watchlist_max_age_days <= 4):
        problems.append("watchlist_max_age_days must be between 0 and 4 (hard rule)")
    if r.max_quote_age_minutes <= 0 or r.vix_max_age_minutes_live <= 0:
        problems.append("quote/VIX age limits must be > 0")
    if r.sma_fast < 2 or r.sma_fast >= r.sma_slow:
        problems.append("sma_fast must be >= 2 and shorter than sma_slow")
    if r.realized_vol_days < 5:
        problems.append("realized_vol_days must be >= 5")
    if r.candles_countback < r.sma_slow + 1 or r.candles_countback < r.realized_vol_days + 2:
        problems.append("candles_countback must be longer than sma_slow and realized_vol_days")
    if r.max_iv_to_realized <= 0 or r.max_spread_pct_of_mid <= 0:
        problems.append("IV/realized and spread limits must be > 0")
    if r.min_open_interest < 0 or r.min_volume < 0:
        problems.append("open interest / volume minimums must be >= 0")
    if not (0 < r.vix_low < r.vix_high):
        problems.append("VIX low must be below VIX high")
    if r.underlying_move_pct <= 0:
        problems.append("underlying_move_pct must be > 0")
    if r.max_per_symbol < 1 or r.max_ideas < 1:
        problems.append("max_ideas and max_per_symbol must be >= 1")
    if r.max_ideas > 10:
        problems.append("max_ideas cannot be above 10 (hard rule)")
    if len(r.symbols) > 150:
        problems.append("at most 150 symbols")
    if not (0 < r.spread_short_delta_min < r.spread_short_delta_max <= r.min_delta):
        problems.append("debit spread short delta range must sit below the long delta range")
    if not (0 < r.prefer_spread_above_iv_rv <= r.spread_max_iv_to_realized):
        problems.append("debit spread IV/realized thresholds invalid")
    if r.min_reward_risk <= 0 or r.max_extension <= 0 or r.event_forward_vol_ratio <= 1:
        problems.append("reward/risk and extension must be > 0; event ratio must be > 1")
    if not (0 <= r.max_chase_pct <= 20):
        problems.append("max_chase_pct must be 0-20")
    if r.max_credits_per_scan < 10 or not (1 <= r.workers <= 16):
        problems.append("max_credits_per_scan must be >= 10 and workers 1-16")
    if not r.chain_dte_targets or any(int(x) < 1 for x in r.chain_dte_targets):
        problems.append("chain_dte_targets must be positive day counts")
    dr = r.chain_delta_range
    if len(dr) != 2 or not (0 < dr[0] < dr[1] < 1):
        problems.append("chain_delta_range must be [low, high] with 0 < low < high < 1")
    weights = r.score_weights
    if any(not (0 <= w <= 100) for w in weights.values()):
        problems.append("score weights must each be between 0 and 100")
    elif sum(weights.values()) <= 0:
        problems.append("at least one score weight must be above 0")
    if not (0 <= r.news_items <= 10) or not (1 <= r.news_lookback_days <= 30):
        problems.append("news items must be 0-10 and lookback 1-30 days")
    cs = r.credit_spreads
    if not (0 < cs.short_delta_min <= cs.short_delta_max < 1):
        problems.append("credit spread short delta range invalid")
    if cs.min_dte < 1 or cs.min_dte > cs.max_dte:
        problems.append("credit spread dte range invalid")
    if cs.width <= 0 or cs.take_profit_pct_of_credit <= 0 or cs.stop_loss_pct_of_credit <= 0:
        problems.append("credit spread width / profit / stop must be > 0")
    if problems:
        raise RulesError("rules: " + "; ".join(problems))


# ---- Settings page support ----------------------------------------------------

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z.]{0,9}$")

# (section, key) -> (label, help). Order here is the order on the settings page.
FIELD_INFO: dict[tuple[str, str], tuple[str, str]] = {
    ("universe", "symbols"): ("Symbols", "Comma-separated tickers, e.g. SPY, QQQ, IWM"),
    ("universe", "max_ideas"): ("Max ideas", "1-10; the list is never padded"),
    ("universe", "max_per_symbol"): ("Max ideas per symbol", "1 = spread ideas across names"),
    ("universe", "etfs"): ("Which symbols are ETFs", "everything else is flagged as a single stock (Deloitte restricted list check)"),
    ("account", "account_size"): ("Account size ($)", ""),
    ("account", "max_risk_per_trade_pct"): ("Max risk per trade (%)", "of account size"),
    ("account", "max_total_open_risk_pct"): ("Max total open risk (%)", "logged trades + new ideas"),
    ("account", "risk_basis"): ("Risk basis", "premium = full premium (true max loss); stop = premium x stop %"),
    ("direction", "sma_fast"): ("Fast SMA (days)", ""),
    ("direction", "sma_slow"): ("Slow SMA (days)", ""),
    ("long_options", "min_dte"): ("Min days to expiry", "0DTE never allowed"),
    ("long_options", "max_dte"): ("Max days to expiry", ""),
    ("long_options", "min_delta"): ("Min delta", "absolute value"),
    ("long_options", "max_delta"): ("Max delta", "absolute value"),
    ("long_options", "max_iv_to_realized"): ("Max IV / realized vol", ""),
    ("long_options", "realized_vol_days"): ("Realized vol window (days)", ""),
    ("long_options", "max_extension"): ("Don't chase: max stretch from SMA20", "in typical 20-day moves; above = wait for a pullback"),
    ("debit_spreads", "enabled"): ("Debit spreads enabled", "used when options are expensive"),
    ("debit_spreads", "prefer_spread_above_iv_rv"): ("Prefer spread when IV/realized above", "below this, buy outright"),
    ("debit_spreads", "max_iv_to_realized"): ("Max IV / realized for spreads", "above = premium too rich, no trade"),
    ("debit_spreads", "short_delta_min"): ("Sold leg min delta", ""),
    ("debit_spreads", "short_delta_max"): ("Sold leg max delta", ""),
    ("debit_spreads", "min_reward_risk"): ("Min reward / risk", "max profit / debit"),
    ("events", "avoid_earnings"): ("Avoid holding through earnings/events", "known dates + term-structure detection"),
    ("events", "forward_vol_ratio"): ("Event detection sensitivity", "forward vol / calmest vol; lower = more cautious"),
    ("entry", "max_chase_pct"): ("Don't pay more than mid + (%)", ""),
    ("liquidity", "min_open_interest"): ("Min open interest", ""),
    ("liquidity", "min_volume"): ("Min volume", ""),
    ("liquidity", "max_spread_pct_of_mid"): ("Max bid/ask spread (% of mid)", ""),
    ("liquidity", "max_quote_age_minutes"): ("Max quote age (minutes, live)", ""),
    ("exits", "target_pct"): ("Profit target (%)", ""),
    ("exits", "stop_pct"): ("Stop loss (%)", ""),
    ("exits", "time_exit_dte"): ("Time exit (days to expiry)", ""),
    ("vix", "low"): ("VIX low regime below", ""),
    ("vix", "high"): ("VIX high regime above", ""),
    ("vix", "no_new_longs_above"): ("No new long options above VIX", ""),
    ("vix", "max_age_minutes_live"): ("Max VIX age (minutes, live)", ""),
    ("alerts", "underlying_move_pct"): ("Underlying move alert (%)", ""),
    ("modes", "auto_scan_minutes"): ("Auto-scan every (minutes, live)", ""),
    ("modes", "refresh_min_seconds"): ("Min seconds between scans", "30 or more (hard rule)"),
    ("modes", "watchlist_max_age_days"): ("Watchlist max data age (days)", "4 or less (hard rule)"),
    ("scoring", "trend"): ("Trend weight", "relative weights, scaled to 100; 0 = ignore"),
    ("scoring", "vol_edge"): ("Volatility edge weight", "cheap options (longs) / rich options (spreads)"),
    ("scoring", "payoff"): ("Payoff weight", "breakeven vs expected move, reward/risk"),
    ("scoring", "liquidity"): ("Liquidity weight", "tight bid/ask, open interest, volume"),
    ("scoring", "days_to_expiry"): ("Days-to-expiry weight", "best at 30 days"),
    ("scoring", "delta"): ("Delta weight", "best in the middle of the delta range"),
    ("scoring", "market_alignment"): ("Market & sector alignment weight", "S&P 500 and sector ETF trend agree with the trade; 0 = shown, not scored"),
    ("news", "enabled"): ("Show news headlines", "1 credit per idea per scan (cached 30 min)"),
    ("news", "items"): ("Headlines per idea", "0-10"),
    ("news", "lookback_days"): ("News lookback (days)", "1-30"),
    ("data", "chain_dte_targets"): ("Chain expirations near (days)", "comma-separated; fewer = fewer credits"),
    ("data", "chain_delta_range"): ("Chain delta range requested", "low, high; a bit wider than the rule"),
    ("data", "candles_countback"): ("Daily candles fetched", ""),
    ("data", "max_credits_per_scan"): ("Max credits per scan", "scan stops fetching chains past this"),
    ("data", "workers"): ("Parallel requests", "1-16"),
    ("credit_spreads", "enabled"): ("Credit spreads enabled", "optional second strategy"),
    ("credit_spreads", "min_dte"): ("Spread min days to expiry", ""),
    ("credit_spreads", "max_dte"): ("Spread max days to expiry", ""),
    ("credit_spreads", "short_delta_min"): ("Short leg min delta", ""),
    ("credit_spreads", "short_delta_max"): ("Short leg max delta", ""),
    ("credit_spreads", "width"): ("Spread width ($)", ""),
    ("credit_spreads", "take_profit_pct_of_credit"): ("Take profit (% of credit)", ""),
    ("credit_spreads", "stop_loss_pct_of_credit"): ("Stop at loss of (% of credit)", ""),
    ("credit_spreads", "time_exit_dte"): ("Spread time exit (days to expiry)", ""),
}

SECTION_TITLES = {
    "universe": "Universe", "account": "Account & risk", "direction": "Trend",
    "long_options": "Buying options", "liquidity": "Liquidity", "exits": "Exits",
    "debit_spreads": "Debit spreads", "events": "Earnings & events", "entry": "Entry",
    "vix": "VIX", "alerts": "Alerts", "modes": "Scanning", "data": "Data / credits",
    "credit_spreads": "Credit spreads (optional)", "scoring": "Score weights", "news": "News",
}

CHOICES = {("account", "risk_basis"): ["premium", "stop"]}


def _get(rules: Rules, section: str, key: str):
    if section == "credit_spreads":
        return getattr(rules.credit_spreads, key)
    return getattr(rules, _MAP[(section, key)])


def _kind(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, list):
        if value and all(isinstance(v, int) and not isinstance(v, bool) for v in value):
            return "list_int"
        if value and all(isinstance(v, (int, float)) for v in value):
            return "list_float"
        return "list_str"
    return "str"


_DEFAULTS = Rules()


_SECTION_ORDER = ["universe", "account", "scoring", "news"]   # then the rest in FIELD_INFO order


def settings_schema(rules: Rules) -> list[dict]:
    out = []
    items = sorted(FIELD_INFO.items(), key=lambda kv: (
        _SECTION_ORDER.index(kv[0][0]) if kv[0][0] in _SECTION_ORDER else len(_SECTION_ORDER)))
    for (section, key), (label, help_) in items:
        value = _get(rules, section, key)
        out.append({
            "section": section, "section_title": SECTION_TITLES.get(section, section),
            "key": key, "label": label, "help": help_,
            "kind": _kind(_get(_DEFAULTS, section, key)), "value": value,
            "choices": CHOICES.get((section, key)),
        })
    return out


def coerce(kind: str, raw):
    """Convert a value from the settings form into the TOML type for that field."""
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("true", "1", "yes", "on")
    if kind == "int":
        f = float(raw)
        if f != int(f):
            raise ValueError("must be a whole number")
        return int(f)
    if kind == "float":
        f = float(raw)
        if f != f or f in (float("inf"), float("-inf")):
            raise ValueError("must be a number")
        return float(f)
    items = raw if isinstance(raw, list) else [x for x in str(raw).split(",") if x.strip()]
    if kind == "list_int":
        return [coerce("int", x) for x in items]
    if kind == "list_float":
        return [coerce("float", x) for x in items]
    if kind == "list_str":
        return [str(x).strip().upper() for x in items]
    return str(raw).strip()


def toml_literal(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_literal(v) for v in value) + "]"
    s = str(value)
    if any(c in s for c in "\"\\\n\r\t") or not s.isprintable():
        raise ValueError("text values may not contain quotes, backslashes or control characters")
    return '"' + s + '"'


_SECTION_LINE = re.compile(r"^\s*\[([A-Za-z0-9_]+)\]\s*(#.*)?$")
_KEY_LINE = re.compile(r"^(\s*)([A-Za-z0-9_]+)(\s*=\s*)(.*?)(\s*#.*)?$")


def _bracket_depth(text: str) -> int:
    """Net [ ] depth of a TOML value fragment, ignoring brackets inside strings and comments."""
    depth, in_str = 0, None
    for ch in text:
        if in_str:
            if ch == in_str:
                in_str = None
        elif ch in "\"'":
            in_str = ch
        elif ch == "#":
            break
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
    return depth


def update_toml_text(text: str, changes: dict[tuple[str, str], object]) -> str:
    """Replace values in place, keeping comments and layout (multi-line arrays are
    collapsed to one line). Missing keys are added to their section."""
    lines = text.splitlines()
    out: list[str] = []
    section = None
    done = set()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _SECTION_LINE.match(line)
        if m:
            section = m.group(1)
            out.append(line)
            i += 1
            continue
        m = _KEY_LINE.match(line)
        if m and (section, m.group(2)) in changes:
            key = (section, m.group(2))
            comment = m.group(5) or ""
            depth = _bracket_depth(m.group(4))
            j = i
            while depth > 0 and j + 1 < len(lines):      # swallow the rest of a multi-line array
                j += 1
                depth += _bracket_depth(lines[j])
                if depth <= 0 and "#" in lines[j]:
                    comment = "  " + lines[j][lines[j].index("#"):]
            out.append(m.group(1) + m.group(2) + m.group(3) + toml_literal(changes[key]) + comment)
            done.add(key)
            i = j + 1
            continue
        out.append(line)
        i += 1
    for (sec, key), value in changes.items():
        if (sec, key) in done:
            continue
        header = next((n for n, l in enumerate(out)
                       if (m := _SECTION_LINE.match(l)) and m.group(1) == sec), None)
        new_line = f"{key} = {toml_literal(value)}"
        if header is None:
            out += ["", f"[{sec}]", new_line]
        else:
            out.insert(header + 1, new_line)
    return "\n".join(out) + "\n"


def save_settings(path: Path | str | None, form: dict) -> Rules:
    """Validate form values ({"section.key": value}) and write them to rules.toml.
    Raises RulesError (nothing written) if anything is invalid."""
    p = Path(path) if path else DEFAULT_RULES
    current = load_rules(p)
    schema = {(f["section"], f["key"]): f for f in settings_schema(current)}
    changes = {}
    errors = []
    for name, raw in form.items():
        sec, _, key = str(name).partition(".")
        field_ = schema.get((sec, key))
        if field_ is None:
            errors.append(f"unknown setting {name}")
            continue
        try:
            value = coerce(field_["kind"], raw)
            if field_["choices"] and value not in field_["choices"]:
                raise ValueError("must be one of " + ", ".join(field_["choices"]))
            toml_literal(value)
        except (TypeError, ValueError) as e:
            errors.append(f"{field_['label']}: {e}")
            continue
        if value != field_["value"]:
            changes[(sec, key)] = value
    if errors:
        raise RulesError("; ".join(errors))
    if not changes:
        return current
    text = p.read_text(encoding="utf-8")
    new_text = update_toml_text(text, changes)
    new_rules = rules_from_dict(tomllib.loads(new_text))   # validates; raises before writing
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "rules.backup.toml").write_text(text, encoding="utf-8")
    tmp = p.with_suffix(".toml.tmp")
    tmp.write_text(new_text, encoding="utf-8")
    os.replace(tmp, p)
    return new_rules
