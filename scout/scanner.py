"""One scan: VIX -> trend per symbol -> option chain -> filters -> rank -> size.

Hard rules enforced here:
- stale or missing data => no recommendation (watchlist mode: labelled, not tradable)
- no VIX => no ideas; VIX above the limit => no new long options
- never pad the list: fewer than max_ideas (or zero) is a normal outcome
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import analysis, filters as F
from .clock import age_minutes, days_to_expiry, is_regular_session, now_ny
from .config import Rules
from .exits import credit_levels, long_levels
from .models import Idea, OptionContract, ScanResult
from .providers.base import DataError
from .sizing import credit_spread_size, long_option_size

DEMO, WATCHLIST, LIVE = "demo", "watchlist", "live"


@dataclass
class Candidate:
    score: float
    key: str
    symbol: str
    strategy: str
    limit: float           # debit (long) or credit (spread), per share
    width: float | None
    build: callable        # (contracts, max_loss) -> Idea


def max_age_for(mode: str, rules: Rules) -> float:
    """Maximum quote age in minutes for this mode."""
    if mode == WATCHLIST:
        return rules.watchlist_max_age_days * 24 * 60
    return rules.max_quote_age_minutes


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def score_long(c: OptionContract, rules: Rules, dte: int, ivrv: float,
               price: float, s20: float, s50: float) -> tuple[float, dict]:
    mid_d = (rules.min_delta + rules.max_delta) / 2
    half = max((rules.max_delta - rules.min_delta) / 2, 1e-6)
    parts = {
        "delta": _clip(1 - abs(abs(c.delta) - mid_d) / half),
        "iv/rv": _clip((rules.max_iv_to_realized - ivrv) / max(rules.max_iv_to_realized - 0.8, 0.1)),
        "spread": _clip(1 - (c.spread_pct_of_mid() or 99) / rules.max_spread_pct_of_mid),
        "liquidity": 0.5 * _clip(math.log10(max(c.open_interest, 1)) / 4)
                     + 0.5 * _clip(math.log10(max(c.volume, 1)) / 3.5),
        "dte": _clip(1 - abs(dte - 30) / 20),
        "trend": _clip((abs(price / s20 - 1) + abs(s20 / s50 - 1)) / 0.04),
    }
    w = {"delta": 0.20, "iv/rv": 0.20, "spread": 0.20, "liquidity": 0.15, "dte": 0.10, "trend": 0.15}
    return round(100 * sum(parts[k] * w[k] for k in w), 1), parts


def fmt_exp(d) -> str:
    return d.strftime("%b %d %Y")


def run_scan(mode: str, provider, vix_source, rules: Rules, open_risk: float = 0.0,
             now: datetime | None = None, held_keys: set[str] | None = None) -> ScanResult:
    now = now or now_ny()
    today = now.date()
    res = ScanResult(mode=mode, started=now)
    provider.begin_scan()
    counts: Counter = Counter()
    max_age = max_age_for(mode, rules)

    try:
        _scan_body(mode, provider, vix_source, rules, open_risk, now, today, res, counts, max_age,
                   held_keys or set())
    finally:
        res.rejections = dict(counts.most_common())
        res.stats = provider.stats
        res.finished = now_ny()
    return res


def _scan_body(mode, provider, vix_source, rules, open_risk, now, today, res, counts, max_age, held_keys):
    # ---- market hours (live only) -------------------------------------------
    if mode == LIVE:
        status = provider.market_open(today)
        if status is False or not is_regular_session(now):
            res.notes.append("Market closed. Live mode makes no recommendations outside "
                             "regular hours (9:30-16:00 ET, trading days).")
            return

    # ---- VIX ------------------------------------------------------------------
    allow_longs = True
    try:
        vix = vix_source.vix(want_intraday=(mode != WATCHLIST))
        vix_age = age_minutes(vix.as_of, now)
        limit = (rules.watchlist_max_age_days * 1440 if mode == WATCHLIST
                 else rules.vix_max_age_minutes_live)
        res.vix = vix
        if vix_age is None or vix_age > limit:
            res.errors.append(f"VIX is stale ({vix.source}, as of {vix.as_of:%Y-%m-%d %H:%M} ET). "
                              "No VIX = no ideas.")
            vix = None
    except DataError as e:
        res.errors.append(f"No VIX value: {e}. No VIX = no ideas.")
        vix = None
    if vix is None:
        res.vix_regime = None
        _prices_only(provider, rules, now, max_age, res)   # keeps the 1% move alerts working
        return
    res.vix_regime = analysis.vix_regime(vix.value, rules.vix_low, rules.vix_high)
    if vix.value > rules.vix_no_new_longs_above:
        allow_longs = False
        res.notes.append(f"VIX {vix.value:.1f} > {rules.vix_no_new_longs_above:g}: "
                         "no new long options.")
    if not allow_longs and not rules.credit_spreads.enabled:
        return

    # ---- per symbol -------------------------------------------------------------
    candidates: list[Candidate] = []
    oldest = None
    for sym in rules.symbols:
        info = {"symbol": sym}
        res.symbols[sym] = info
        try:
            q = provider.price(sym)
            info["price"] = q.price
            info["price_time"] = q.updated.isoformat()
            age = age_minutes(q.updated, now)
            if age is None or age > max_age:
                info["status"] = "stale price"
                res.errors.append(f"{sym}: price is stale (as of {q.updated:%Y-%m-%d %H:%M} ET); skipped.")
                continue
            oldest = q.updated if oldest is None or q.updated < oldest else oldest

            candles = provider.daily_candles(sym, rules.candles_countback)
            closes = list(candles.closes)
            if candles.dates and candles.dates[-1] >= today:
                closes = closes[:-1]          # use completed sessions only
            if candles.dates and (today - candles.dates[-1]).days > rules.watchlist_max_age_days + 1:
                info["status"] = "stale candles"
                res.errors.append(f"{sym}: daily candles end {candles.dates[-1]}; skipped.")
                continue
            s20 = analysis.sma(closes, rules.sma_fast)
            s50 = analysis.sma(closes, rules.sma_slow)
            rv = analysis.realized_vol(closes, rules.realized_vol_days)
            info.update(sma_fast=s20, sma_slow=s50, realized_vol=rv)
            if s20 is None or s50 is None or rv is None:
                info["status"] = "not enough history"
                res.errors.append(f"{sym}: not enough daily history for SMA/realized vol.")
                continue
            side = analysis.direction(q.price, s20, s50)
            info["direction"] = side
            if side is None:
                info["status"] = "no clear trend: no ideas"
                continue
            info["status"] = f"trend favours {side}s"

            if allow_longs:
                chain = provider.chain(sym, side, rules.chain_dte_targets,
                                       tuple(rules.chain_delta_range))
                res.contracts_seen += len(chain)
                for c in F.filter_long(chain, rules, side, today, now, rv, max_age, counts):
                    candidates.append(_long_candidate(c, mode, rules, today, rv, q.price,
                                                      s20, s50, vix, res.vix_regime))
            if rules.credit_spreads.enabled:
                candidates.extend(_spread_candidates(provider, sym, side, mode, rules, today,
                                                     now, max_age, counts, res, q.price,
                                                     s20, s50, vix, res.vix_regime))
        except DataError as e:
            info["status"] = "data error"
            res.errors.append(f"{sym}: {e}")
    res.data_as_of = oldest

    # ---- rank, cap, size -------------------------------------------------------------
    candidates.sort(key=lambda c: c.score, reverse=True)
    per_symbol: Counter = Counter()
    chosen_risk = 0.0
    for cand in candidates:
        if cand.key in held_keys:
            counts[F.F_HELD] += 1
            continue
        if len(res.ideas) >= rules.max_ideas:
            counts[F.F_TOP_N] += 1
            continue
        if per_symbol[cand.symbol] >= rules.max_per_symbol:
            counts[F.F_SYMBOL_CAP] += 1
            continue
        if cand.width is None:
            size = long_option_size(cand.limit, rules, open_risk + chosen_risk)
        else:
            size = credit_spread_size(cand.limit, cand.width, rules, open_risk + chosen_risk)
        if size.contracts == 0:
            counts[F.F_TOTAL_RISK if size.reason.startswith("total") else F.F_SIZE] += 1
            continue
        idea = cand.build(size.contracts, size.max_loss)
        res.ideas.append(idea)
        per_symbol[cand.symbol] += 1
        idea.risk_budget_used = round(size.contracts * size.risk_per_contract, 2)
        chosen_risk += idea.risk_budget_used

    if not res.ideas and not res.errors:
        if counts.get(F.F_SIZE):
            res.notes.append(
                f"{counts[F.F_SIZE]} contract(s) passed every filter but one contract costs more "
                f"than the ${rules.max_risk_per_trade:,.0f} per-trade risk limit "
                f"({rules.max_risk_per_trade_pct:g}% of ${rules.account_size:,.0f}). "
                "Check account_size in rules.toml.")
        else:
            res.notes.append("No contract passed all rules. That is a valid answer: no trade.")


def _prices_only(provider, rules, now, max_age, res) -> None:
    for sym in rules.symbols:
        info = {"symbol": sym, "status": "no ideas (no usable VIX)"}
        res.symbols[sym] = info
        try:
            q = provider.price(sym)
        except DataError as e:
            info["status"] = "data error"
            res.errors.append(f"{sym}: {e}")
            continue
        info["price"] = q.price
        info["price_time"] = q.updated.isoformat()
        age = age_minutes(q.updated, now)
        if age is None or age > max_age:
            info["status"] = "stale price"


def _long_candidate(c: OptionContract, mode, rules, today, rv, price, s20, s50, vix, regime) -> Candidate:
    dte = days_to_expiry(c.expiration, today)
    ivrv = c.iv / rv
    score, parts = score_long(c, rules, dte, ivrv, price, s20, s50)
    limit = round(c.fair_mid(), 2)
    lv = long_levels(limit, c.expiration, rules)
    tradable = mode != WATCHLIST
    kind = "Call" if c.side == "call" else "Put"
    arrow = ">" if c.side == "call" else "<"
    why = [
        f"Trend: price {price:.2f} {arrow} SMA{rules.sma_fast} {s20:.2f} {arrow} SMA{rules.sma_slow} {s50:.2f}",
        f"Delta {abs(c.delta):.2f} (rule {rules.min_delta:g}-{rules.max_delta:g})",
        f"IV {c.iv:.1%} vs {rules.realized_vol_days}-day realized {rv:.1%} = {ivrv:.2f}x "
        f"(max {rules.max_iv_to_realized:g}x)",
        f"Spread {c.spread_pct_of_mid():.1f}% of mid; open interest {c.open_interest:,}; volume {c.volume:,}",
        f"VIX {vix.value:.1f} ({regime})",
        "Score parts: " + ", ".join(f"{k} {v:.2f}" for k, v in parts.items()),
    ]

    def build(n: int, max_loss: float) -> Idea:
        if tradable:
            order = (f"Buy to Open {n} {c.underlying} {fmt_exp(c.expiration)} {c.strike:g} {kind}, "
                     f"Limit ${limit:.2f}, Day")
        else:
            order = "Reference only: delayed data, not a tradable price. Get a live quote in Fidelity."
        return Idea(
            key=c.symbol, strategy=f"long_{c.side}", underlying=c.underlying, side=c.side,
            expiration=c.expiration, dte=dte,
            legs=[{"action": "BUY", "symbol": c.symbol, "side": c.side, "strike": c.strike}],
            limit_price=limit, contracts=n, max_loss=max_loss,
            target_price=lv.target, stop_price=lv.stop, time_exit_date=lv.time_exit_date,
            delta=c.delta, iv_to_realized=round(ivrv, 2), spread_pct=round(c.spread_pct_of_mid(), 2),
            open_interest=c.open_interest, volume=c.volume, score=score, why=why,
            order_text=order, quote_time=c.updated, tradable=tradable,
            underlying_price=price,
        )

    return Candidate(score, c.symbol, c.underlying, f"long_{c.side}", limit, None, build)


def _spread_candidates(provider, sym, trend_side, mode, rules, today, now, max_age, counts,
                       res, price, s20, s50, vix, regime) -> list[Candidate]:
    """Bullish trend -> put credit spread; bearish -> call credit spread."""
    cs = rules.credit_spreads
    side = "put" if trend_side == "call" else "call"
    targets = [t for t in rules.chain_dte_targets if cs.min_dte <= t <= cs.max_dte] or [cs.min_dte, cs.max_dte]
    chain = provider.chain(sym, side, targets, (0.02, min(0.99, cs.short_delta_max + 0.02)))
    res.contracts_seen += len(chain)
    by_key = {(c.expiration, round(c.strike, 2)): c for c in chain}
    local: Counter = Counter()
    out = []
    for short in chain:
        reason = F.check_credit_short_leg(short, rules, side, today, now, max_age)
        if reason:
            local[reason] += 1
            continue
        wing_strike = short.strike - cs.width if side == "put" else short.strike + cs.width
        wing = by_key.get((short.expiration, round(wing_strike, 2)))
        if wing is None:
            local[F.F_NO_WING] += 1
            continue
        reason = F.check_credit_long_leg(wing, rules, now, max_age)
        if reason:
            local["wing: " + reason] += 1
            continue
        credit = round(short.fair_mid() - wing.fair_mid(), 2)
        if credit <= 0.05:
            local[F.F_CREDIT] += 1
            continue
        out.append(_spread_candidate(short, wing, credit, side, mode, rules, today, price,
                                     s20, s50, vix, regime))
    for k, v in local.items():
        counts["spread: " + k] += v
    return out


def _spread_candidate(short, wing, credit, side, mode, rules, today, price, s20, s50, vix, regime):
    cs = rules.credit_spreads
    dte = days_to_expiry(short.expiration, today)
    lv = credit_levels(credit, short.expiration, rules)
    tradable = mode != WATCHLIST
    kind = "Put" if side == "put" else "Call"
    mid_d = (cs.short_delta_min + cs.short_delta_max) / 2
    half = max((cs.short_delta_max - cs.short_delta_min) / 2, 1e-6)
    worst_sp = max(short.spread_pct_of_mid() or 99, wing.spread_pct_of_mid() or 99)
    parts = {
        "credit/width": _clip((credit / cs.width) / 0.33),
        "delta": _clip(1 - abs(abs(short.delta) - mid_d) / half),
        "spread": _clip(1 - worst_sp / rules.max_spread_pct_of_mid),
        "liquidity": 0.5 * _clip(math.log10(max(min(short.open_interest, wing.open_interest), 1)) / 4)
                     + 0.5 * _clip(math.log10(max(min(short.volume, wing.volume), 1)) / 3.5),
        "dte": _clip(1 - abs(dte - 35) / 15),
    }
    w = {"credit/width": 0.3, "delta": 0.2, "spread": 0.2, "liquidity": 0.2, "dte": 0.1}
    score = round(100 * sum(parts[k] * w[k] for k in w), 1)
    strikes = f"{short.strike:g}/{wing.strike:g}"
    why = [
        f"Trend favours {'up' if side == 'put' else 'down'}side: sell {kind.lower()}s on the other side",
        f"Short delta {abs(short.delta):.2f} (rule {cs.short_delta_min:g}-{cs.short_delta_max:g})",
        f"Credit ${credit:.2f} on ${cs.width:g} wide = {credit / cs.width:.0%} of width",
        f"Worst leg spread {worst_sp:.1f}% of mid",
        f"VIX {vix.value:.1f} ({regime})",
        "Score parts: " + ", ".join(f"{k} {v:.2f}" for k, v in parts.items()),
    ]

    def build(n: int, max_loss: float) -> Idea:
        if tradable:
            order = (f"Sell to Open {n} {short.underlying} {fmt_exp(short.expiration)} {strikes} "
                     f"{kind} Credit Spread, Limit credit ${credit:.2f}, Day "
                     f"(Sell {short.strike:g} {kind} / Buy {wing.strike:g} {kind})")
        else:
            order = "Reference only: delayed data, not a tradable price. Get a live quote in Fidelity."
        return Idea(
            key=f"{short.symbol}/{wing.symbol}", strategy=f"{side}_credit_spread",
            underlying=short.underlying, side=side, expiration=short.expiration, dte=dte,
            legs=[{"action": "SELL", "symbol": short.symbol, "side": side, "strike": short.strike},
                  {"action": "BUY", "symbol": wing.symbol, "side": side, "strike": wing.strike}],
            limit_price=credit, contracts=n, max_loss=max_loss,
            target_price=lv.target, stop_price=lv.stop, time_exit_date=lv.time_exit_date,
            delta=short.delta, iv_to_realized=None, spread_pct=round(worst_sp, 2),
            open_interest=min(short.open_interest, wing.open_interest),
            volume=min(short.volume, wing.volume), score=score, why=why, order_text=order,
            quote_time=min(short.updated, wing.updated), tradable=tradable, underlying_price=price,
        )

    return Candidate(score, f"{short.symbol}/{wing.symbol}", short.underlying, f"{side}_credit_spread",
                     credit, float(cs.width), build)
