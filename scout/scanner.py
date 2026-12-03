"""One scan, run the way an options desk would triage a book of names:

  1. Market: VIX present and fresh (no VIX = no ideas); regime decides what's allowed.
  2. Each name: trend (price vs SMA20/SMA50) and momentum; skip if no trend or if the
     move is already stretched (don't chase).
  3. Events: known earnings date, plus a term-structure check (a volatility bump in an
     expiry usually means earnings or another event). Don't hold long premium through it.
  4. Volatility: implied vs realized. Cheap -> buy the call/put outright. Rich -> debit
     spread (sell a further strike to give back the rich premium). Too rich -> no trade.
  5. Liquidity and price: OI, volume, bid/ask, quote age; size to the per-trade risk limit.
  6. Rank by a score, cap per name and in total. Never pad the list.

Hard rules enforced here: stale or missing data => no recommendation (watchlist mode:
labelled, not tradable); no 0DTE; nothing is ever sent to a broker.
"""
from __future__ import annotations

import math
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime

from . import analysis, filters as F
from . import sectors
from .clock import age_minutes, days_to_expiry, is_regular_session, now_ny
from .config import Rules
from .exits import credit_levels, long_levels
from .models import Idea, OptionContract, ScanResult
from .providers.base import DataError
from concurrent.futures import as_completed
from .sizing import credit_spread_size, long_option_size

DEMO, WATCHLIST, LIVE = "demo", "watchlist", "live"


@dataclass
class Candidate:
    score: float
    key: str
    symbol: str
    strategy: str
    limit: float           # debit (long / debit spread) or credit (credit spread), per share
    width: float | None    # set only for credit spreads (sizing uses width - credit)
    build: callable        # (contracts, max_loss) -> Idea
    parts: dict | None = None   # score parts, each 0-1
    bias: str = ""              # trend direction the trade bets on: "call" = up, "put" = down
    market: dict | None = None  # market & sector alignment, filled after all names are scanned


@dataclass
class Ctx:
    """Everything known about one underlying when its contracts are judged."""
    sym: str
    side: str
    price: float
    s20: float
    s50: float
    rv: float
    ret20: float | None
    ext: float | None
    etf: bool
    earnings: object        # date | None | "unknown"
    events: dict = field(default_factory=dict)
    atm_ivs: dict = field(default_factory=dict)


def max_age_for(mode: str, rules: Rules) -> float:
    """Maximum quote age in minutes for this mode."""
    if mode == WATCHLIST:
        return rules.watchlist_max_age_days * 24 * 60
    return rules.max_quote_age_minutes


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def fmt_exp(d) -> str:
    return d.strftime("%b %d %Y")


def _money(x: float) -> str:
    return f"${x:,.2f}"


def _weighted(parts: dict, weights: dict) -> float:
    """Weighted average of the score parts present, scaled to 0-100 (weights are relative)."""
    keys = [k for k in parts if weights.get(k, 0) > 0]
    total = sum(weights[k] for k in keys)
    if total <= 0:
        return 0.0
    return round(100 * sum(parts[k] * weights[k] for k in keys) / total, 1)


# ---------------------------------------------------------------------------------
def run_scan(mode: str, provider, vix_source, rules: Rules, open_risk: float = 0.0,
             now: datetime | None = None, held_keys: set[str] | None = None) -> ScanResult:
    now = now or now_ny()
    today = now.date()
    res = ScanResult(mode=mode, started=now)
    provider.begin_scan()
    counts: Counter = Counter()
    try:
        _scan_body(mode, provider, vix_source, rules, open_risk, now, today, res, counts,
                   max_age_for(mode, rules), held_keys or set())
    finally:
        res.rejections = dict(counts.most_common())
        res.stats = provider.stats
        res.finished = now_ny()
    return res


def _scan_body(mode, provider, vix_source, rules, open_risk, now, today, res, counts, max_age, held_keys):
    if mode == LIVE:
        status = provider.market_open(today)
        if status is False or not is_regular_session(now):
            res.notes.append("Market closed. Live mode makes no recommendations outside "
                             "regular hours (9:30-16:00 ET, trading days).")
            return

    # ---- 1. market / VIX --------------------------------------------------------------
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
    allow_longs = vix.value <= rules.vix_no_new_longs_above
    if not allow_longs:
        res.notes.append(f"VIX {vix.value:.1f} > {rules.vix_no_new_longs_above:g}: no new outright "
                         "long options; only debit spreads (defined, cheaper premium).")
        if not rules.debit_spreads and not rules.credit_spreads.enabled:
            return

    # ---- 2-5. each name, in parallel ---------------------------------------------------
    lock = threading.Lock()
    candidates: list[Candidate] = []
    oldest: list = []
    budget_hit = []

    def work(sym: str):
        local = Counter()
        info = {"symbol": sym}
        try:
            cands = _scan_symbol(sym, mode, provider, rules, now, today, max_age, vix, res.vix_regime,
                                 allow_longs, local, info, budget_hit, res)
        except DataError as e:
            info["status"] = "data error"
            cands = []
            with lock:
                res.errors.append(f"{sym}: {e}")
        with lock:
            res.contracts_seen += info.pop("_seen", 0)
            res.symbols[sym] = info
            counts.update(local)
            candidates.extend(cands)
            if info.get("price_time_dt"):
                oldest.append(info.pop("price_time_dt"))

    with ThreadPoolExecutor(max_workers=rules.workers) as pool:
        list(pool.map(work, rules.symbols))
    res.symbols = {s: res.symbols[s] for s in rules.symbols if s in res.symbols}
    res.data_as_of = min(oldest) if oldest else None
    if budget_hit:
        res.notes.append(f"Credit budget of {rules.max_credits_per_scan:,} reached: "
                         f"{len(budget_hit)} name(s) were not checked ({', '.join(sorted(budget_hit)[:12])}"
                         f"{'...' if len(budget_hit) > 12 else ''}).")

    # ---- market & sector context; re-score with it ---------------------------------------
    dirs = _market_context(provider, rules, now, today, max_age, res, candidates)
    for cand in candidates:
        cand.market = _alignment(cand.bias, cand.symbol, dirs, res)
        if cand.parts is not None and "market" in cand.parts:
            cand.parts["market"] = cand.market["score"]
            cand.score = _weighted(cand.parts, rules.score_weights)

    # ---- 6. rank, cap, size --------------------------------------------------------------
    candidates.sort(key=lambda c: c.score, reverse=True)
    per_symbol: Counter = Counter()
    for cand in candidates:
        if cand.key in held_keys or set(cand.key.split("/")) & held_keys:
            counts[F.F_HELD] += 1
            continue
        if len(res.ideas) >= rules.max_ideas:
            counts[F.F_TOP_N] += 1
            continue
        if per_symbol[cand.symbol] >= rules.max_per_symbol:
            counts[F.F_SYMBOL_CAP] += 1
            continue
        if cand.width is None:
            size = long_option_size(cand.limit, rules, open_risk)
        else:
            size = credit_spread_size(cand.limit, cand.width, rules, open_risk)
        if size.contracts == 0:
            counts[F.F_TOTAL_RISK if size.reason.startswith("total") else F.F_SIZE] += 1
            continue
        idea = cand.build(size.contracts, size.max_loss)
        idea.risk_budget_used = round(size.contracts * size.risk_per_contract, 2)
        idea.score = cand.score
        idea.score_parts = {k: round(v, 2) for k, v in (cand.parts or {}).items()}
        idea.score_weights = ({k: v for k, v in rules.score_weights.items() if k in idea.score_parts}
                              if cand.width is None else dict(_CREDIT_WEIGHTS))
        idea.market = cand.market or {}
        res.ideas.append(idea)
        per_symbol[cand.symbol] += 1
    _attach_news(provider, rules, today, res)

    if res.ideas:
        total = sum(i.risk_budget_used for i in res.ideas)
        room = max(0.0, rules.max_total_open_risk - open_risk)
        if total > room:
            res.notes.append(
                f"These {len(res.ideas)} ideas together would risk {_money(total)}; your total open "
                f"risk cap leaves room for {_money(room)}. Pick the best ones; don't take them all.")
    elif not res.errors:
        if counts.get(F.F_SIZE):
            res.notes.append(
                f"{counts[F.F_SIZE]} trade(s) passed every filter but even 1 contract risks more than "
                f"the {_money(rules.max_risk_per_trade)} per-trade limit "
                f"({rules.max_risk_per_trade_pct:g}% of {_money(rules.account_size)}).")
        else:
            res.notes.append("No trade passed all rules. That is a valid answer: no trade.")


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


# ---------------------------------------------------------------------------------
def _trend_info(sym, provider, rules, now, today, max_age, info):
    """Price, daily closes, SMAs, realized vol and trend for one symbol (fills `info`).
    Returns (price, s20, s50, rv, ret20, ext, side) or None without enough history.
    Raises DataError for stale data."""
    q = provider.price(sym)
    info["price"] = q.price
    info["price_time"] = q.updated.isoformat()
    age = age_minutes(q.updated, now)
    if age is None or age > max_age:
        info["status"] = "stale price"
        raise DataError(f"price is stale (as of {q.updated:%Y-%m-%d %H:%M} ET); skipped")
    info["price_time_dt"] = q.updated

    candles = provider.daily_candles(sym, rules.candles_countback)
    closes, dates = list(candles.closes), list(candles.dates)
    if dates and dates[-1] >= today:
        closes, dates = closes[:-1], dates[:-1]     # completed sessions only
    if dates and (today - dates[-1]).days > rules.watchlist_max_age_days + 1:
        info["status"] = "stale candles"
        raise DataError(f"daily candles end {dates[-1]}; skipped")
    prev = [c for c, d in zip(closes, dates) if d < q.updated.date()] if dates else closes
    info["chg1d"] = (q.price / prev[-1] - 1) if prev and prev[-1] else None
    s20 = analysis.sma(closes, rules.sma_fast)
    s50 = analysis.sma(closes, rules.sma_slow)
    rv = analysis.realized_vol(closes, rules.realized_vol_days)
    info.update(sma_fast=s20, sma_slow=s50, realized_vol=rv)
    if s20 is None or s50 is None or rv is None or rv <= 0:
        info["status"] = "not enough history"
        return None
    ret20 = analysis.pct_change(closes, 20)
    ext = analysis.extension(q.price, s20, rv)
    info.update(ret20=ret20, extension=ext)
    side = analysis.direction(q.price, s20, s50)
    info["direction"] = side
    return q, s20, s50, rv, ret20, ext, side


def _scan_symbol(sym, mode, provider, rules, now, today, max_age, vix, regime, allow_longs,
                 counts, info, budget_hit, res) -> list[Candidate]:
    t = _trend_info(sym, provider, rules, now, today, max_age, info)
    if t is None:
        return []
    q, s20, s50, rv, ret20, ext, side = t
    if side is None:
        info["status"] = "no clear trend"
        return []
    if ext is not None and ((side == "call" and ext > rules.max_extension)
                            or (side == "put" and ext < -rules.max_extension)):
        info["status"] = f"{'up' if side == 'call' else 'down'}trend but stretched: wait for a pullback"
        return []

    etf = sym in rules.etfs
    earn = None
    if not etf and rules.avoid_earnings and hasattr(provider, "earnings"):
        earn = provider.earnings(sym, today)
    info["earnings"] = (earn.isoformat() if isinstance(earn, date) else
                        "n/a (ETF)" if etf else "unknown" if earn == "unknown" else "none scheduled")

    if provider.stats.credits >= rules.max_credits_per_scan:
        info["status"] = "skipped: credit budget reached"
        budget_hit.append(sym)
        return []

    chain = provider.chain(sym, side, rules.chain_dte_targets, tuple(rules.chain_delta_range))
    info["_seen"] = info.get("_seen", 0) + len(chain)
    ctx = Ctx(sym, side, q.price, s20, s50, rv, ret20, ext, etf, earn)
    ctx.atm_ivs = analysis.atm_iv_by_expiry(chain)
    ctx.events = analysis.event_flags(ctx.atm_ivs, today, rules.event_forward_vol_ratio)
    if ctx.atm_ivs:
        near30 = min(ctx.atm_ivs, key=lambda e: abs((e - today).days - 30))
        info["atm_iv"] = ctx.atm_ivs[near30]
        info["iv_rv"] = ctx.atm_ivs[near30] / rv
    if any(ctx.events.values()):
        first = min(e for e, f in ctx.events.items() if f)
        info["event"] = f"vol bump by {first.isoformat()}"
    info["status"] = f"{'up' if side == 'call' else 'down'}trend: checked {len(chain)} contracts"

    out = []
    for c in chain:
        cand = _judge_long_leg(c, chain, ctx, mode, rules, today, now, max_age, vix, regime,
                               allow_longs, counts)
        if cand:
            out.append(cand)
    if rules.credit_spreads.enabled:
        out.extend(_credit_spread_candidates(provider, ctx, mode, rules, today, now, max_age,
                                             counts, res, vix, regime))
    return out


def _event_blocks(ctx: Ctx, expiration: date, rules: Rules) -> bool:
    if not rules.avoid_earnings:
        return False
    if isinstance(ctx.earnings, date) and ctx.earnings <= expiration:
        return True
    return bool(ctx.events.get(expiration))


def _judge_long_leg(c, chain, ctx, mode, rules, today, now, max_age, vix, regime, allow_longs,
                    counts) -> Candidate | None:
    reason = F.check_base(c, rules, ctx.side, today, now, max_age)
    if reason:
        # contracts in the sold-leg delta range are expected here; don't count them as rejects
        if not (reason == F.F_DELTA and c.delta is not None and abs(c.delta) < rules.min_delta):
            counts[reason] += 1
        return None
    if _event_blocks(ctx, c.expiration, rules):
        counts[F.F_EVENT] += 1
        return None
    if c.iv is None:
        counts[F.F_IVRV] += 1
        return None
    ratio = c.iv / ctx.rv
    options = []
    long_ok = allow_longs and ratio <= rules.max_iv_to_realized + F.EPS
    if long_ok:
        options.append(_long_candidate(c, ctx, mode, rules, today, vix, regime, ratio))
    if rules.debit_spreads and ratio <= rules.spread_max_iv_to_realized + F.EPS:
        sp = _best_debit_spread(c, chain, ctx, mode, rules, today, now, max_age, vix, regime, ratio)
        if sp:
            options.append(sp)
        elif not long_ok:
            counts[F.F_NO_SPREAD] += 1
            return None
    if not options:
        counts[F.F_RICH if ratio > rules.max_iv_to_realized else F.F_IVRV] += 1
        return None
    # Prefer a structure that fits the per-trade budget, then the higher score.
    fits = [o for o in options if long_option_size(o.limit, rules).contracts > 0]
    pool = fits or options
    return max(pool, key=lambda o: o.score)


# ---- scoring -----------------------------------------------------------------------------
def _trend_score(ctx: Ctx) -> float:
    sep = (abs(ctx.price / ctx.s20 - 1) + abs(ctx.s20 / ctx.s50 - 1)) / 0.04
    mom = 0.5
    if ctx.ret20 is not None:
        typical = ctx.rv * math.sqrt(20 / 252)
        signed = ctx.ret20 if ctx.side == "call" else -ctx.ret20
        mom = _clip(0.5 + signed / (2 * typical)) if typical > 0 else 0.5
    return 0.5 * _clip(sep) + 0.5 * mom


def _liq_score(contracts, rules) -> float:
    oi = min(c.open_interest or 0 for c in contracts)
    vol = min(c.volume or 0 for c in contracts)
    sp = max(c.spread_pct_of_mid() or 99 for c in contracts)
    return (0.35 * _clip(math.log10(max(oi, 1)) / 4) + 0.25 * _clip(math.log10(max(vol, 1)) / 3.5)
            + 0.40 * _clip(1 - sp / rules.max_spread_pct_of_mid))


def _breakeven_score(needed_pct: float, em_pct: float) -> float:
    if em_pct <= 0:
        return 0.0
    return _clip(1 - (needed_pct / em_pct) / 1.5)


def score_long(c: OptionContract, rules: Rules, dte: int, ivrv: float,
               price: float, s20: float, s50: float) -> tuple[float, dict]:
    """Kept for compatibility with the original single-strategy scanner and tests."""
    ctx = Ctx(c.underlying, c.side, price, s20, s50, c.iv / ivrv if ivrv else 0.2, None, None,
              True, None)
    return _score_long_parts(c, ctx, rules, dte, ivrv)


def _score_long_parts(c, ctx, rules, dte, ratio):
    mid_d = (rules.min_delta + rules.max_delta) / 2
    half = max((rules.max_delta - rules.min_delta) / 2, 1e-6)
    prem = c.fair_mid()
    be = c.strike + prem if c.side == "call" else c.strike - prem
    needed = abs(be - ctx.price) / ctx.price
    em = ctx.rv * math.sqrt(max(dte, 1) / 365)
    parts = {
        "trend": _trend_score(ctx),
        "vol edge": _clip((rules.max_iv_to_realized - ratio) / max(rules.max_iv_to_realized - 0.8, 0.1)),
        "payoff": _breakeven_score(needed, em),
        "liquidity": _liq_score([c], rules),
        "dte": _clip(1 - abs(dte - 30) / 20),
        "delta": _clip(1 - abs(abs(c.delta) - mid_d) / half),
        "market": 0.5,          # neutral until the market/sector context is known
    }
    return _weighted(parts, rules.score_weights), parts


# ---- idea builders -------------------------------------------------------------------------
def _common_lines(ctx: Ctx, rules: Rules, vix, regime) -> list[str]:
    arrow = ">" if ctx.side == "call" else "<"
    bias = "Bullish" if ctx.side == "call" else "Bearish"
    mom = f"; {ctx.ret20:+.1%} over 20 days" if ctx.ret20 is not None else ""
    ext = (f"; {abs(ctx.ext):.1f} typical moves from SMA{rules.sma_fast} (not stretched)"
           if ctx.ext is not None else "")
    return [f"{bias}: price {ctx.price:.2f} {arrow} SMA{rules.sma_fast} {ctx.s20:.2f} {arrow} "
            f"SMA{rules.sma_slow} {ctx.s50:.2f}{mom}{ext}",
            f"Market: VIX {vix.value:.1f} ({regime})"]


def _event_line(ctx: Ctx, expiration: date) -> tuple[str, str]:
    if ctx.etf:
        return "ETF: no earnings. Watch scheduled macro events (CPI, Fed).", "ETF (no earnings)"
    if isinstance(ctx.earnings, date):
        return (f"Earnings {ctx.earnings:%b %d} is after expiry {expiration:%b %d}; no earnings risk "
                "in this trade", f"next {ctx.earnings:%b %d}")
    if ctx.earnings is None:
        return "No earnings scheduled before expiry", "none scheduled"
    return ("Earnings date not available on your data plan; option prices show no event bump "
            "before expiry. VERIFY the earnings date in Fidelity before trading",
            "NOT VERIFIED: check")


def _timing(mode: str, limit: float, max_entry: float, lv, label: str, ctx: Ctx, expiration) -> list[str]:
    if mode == WATCHLIST:
        first = ("Next session: get a live quote in Fidelity after 9:45 ET. Only consider it if the "
                 f"stock is still near {ctx.price:.2f} and the trend still holds; recompute the limit "
                 "from the live bid/ask.")
    else:
        first = (f"Enter during regular hours, ideally after 9:45 ET when spreads settle. Limit "
                 f"{_money(limit)} (mid); don't pay more than {_money(max_entry)}. If not filled, "
                 "don't chase: re-check on the next scan.")
    return [
        first,
        f"Exit plan: take profit at {_money(lv.target)} {label}, stop at {_money(lv.stop)}, and close by "
        f"{lv.time_exit_date:%b %d} at the latest (time exit), whichever comes first.",
        "Before entering: Deloitte independence check and pre-clearance"
        + ("" if ctx.etf else " (single stock: check the restricted entity list)") + ".",
    ]


def _max_entry(c_bid_ask: list[OptionContract], limit: float, rules: Rules, is_spread: bool) -> float:
    natural = sum((c.ask if i == 0 else -c.bid) for i, c in enumerate(c_bid_ask)) if is_spread \
        else c_bid_ask[0].ask
    return round(max(limit, min(natural, limit * (1 + rules.max_chase_pct / 100))), 2)


def _long_candidate(c, ctx, mode, rules, today, vix, regime, ratio) -> Candidate:
    dte = days_to_expiry(c.expiration, today)
    score, parts = _score_long_parts(c, ctx, rules, dte, ratio)
    limit = round(c.fair_mid(), 2)
    lv = long_levels(limit, c.expiration, rules)
    tradable = mode != WATCHLIST
    kind = "Call" if c.side == "call" else "Put"
    be = c.strike + limit if c.side == "call" else c.strike - limit
    em = analysis.expected_move(ctx.price, ctx.rv, dte)
    ev_line, ev_label = _event_line(ctx, c.expiration)
    max_entry = _max_entry([c], limit, rules, False)
    why = _common_lines(ctx, rules, vix, regime)[:1] + [
        f"Volatility: IV {c.iv:.1%} vs {rules.realized_vol_days}-day realized {ctx.rv:.1%} = {ratio:.2f}x: "
        f"options are {'cheap' if ratio < 1 else 'fairly priced'}, so buy the {kind.lower()} outright "
        "(full upside, cost = max loss)",
        f"Payoff: breakeven {be:.2f} at expiry ({(be / ctx.price - 1):+.1%}) vs a 1-s.d. expected move "
        f"of +/-{em:.2f} ({em / ctx.price:.1%}) by {c.expiration:%b %d}",
        ev_line,
        f"Liquidity: bid/ask {c.spread_pct_of_mid():.1f}% of mid; open interest {c.open_interest:,}; "
        f"volume {c.volume:,}",
        _common_lines(ctx, rules, vix, regime)[1],
    ]

    def build(n: int, max_loss: float) -> Idea:
        order = (f"Buy to Open {n} {c.underlying} {fmt_exp(c.expiration)} {c.strike:g} {kind}, "
                 f"Limit ${limit:.2f}, Day" if tradable else
                 "Reference only: delayed data, not a tradable price. Get a live quote in Fidelity.")
        return Idea(
            key=c.symbol, strategy=f"long_{c.side}", underlying=c.underlying, side=c.side,
            expiration=c.expiration, dte=dte,
            legs=[{"action": "BUY", "symbol": c.symbol, "side": c.side, "strike": c.strike}],
            limit_price=limit, contracts=n, max_loss=max_loss,
            target_price=lv.target, stop_price=lv.stop, time_exit_date=lv.time_exit_date,
            delta=c.delta, iv_to_realized=round(ratio, 2), spread_pct=round(c.spread_pct_of_mid(), 2),
            open_interest=c.open_interest, volume=c.volume, score=score, why=why,
            order_text=order, quote_time=c.updated, tradable=tradable, underlying_price=ctx.price,
            strategy_label=f"Long {kind.lower()}", asset_type="ETF" if ctx.etf else "Single stock",
            earnings=ev_label, timing=_timing(mode, limit, max_entry, lv, "(+%g%%)" % rules.target_pct,
                                              ctx, c.expiration),
            max_entry=max_entry, max_profit=None, breakeven=round(be, 2), expected_move=round(em, 2),
            reward_risk=None,
        )

    return Candidate(score, c.symbol, c.underlying, f"long_{c.side}", limit, None, build,
                     parts=parts, bias=ctx.side)


def _best_debit_spread(long_leg, chain, ctx, mode, rules, today, now, max_age, vix, regime,
                       ratio) -> Candidate | None:
    """Buy `long_leg`, sell a further-out strike in the same expiry. Picks the sold strike
    with the best score that meets min reward/risk and, if possible, fits the budget."""
    shorts = [s for s in chain
              if s.expiration == long_leg.expiration and s.side == long_leg.side and s.delta is not None
              and rules.spread_short_delta_min - F.EPS <= abs(s.delta) <= rules.spread_short_delta_max + F.EPS
              and ((s.strike > long_leg.strike) if s.side == "call" else (s.strike < long_leg.strike))
              and F.liquid(s, rules, now, max_age)]
    best = None
    for s in shorts:
        cand = _debit_spread_candidate(long_leg, s, ctx, mode, rules, today, vix, regime, ratio)
        if cand is None:
            continue
        fits = long_option_size(cand.limit, rules).contracts > 0
        key = (fits, cand.score)
        if best is None or key > best[0]:
            best = (key, cand)
    return best[1] if best else None


def _debit_spread_candidate(lg, sh, ctx, mode, rules, today, vix, regime, ratio) -> Candidate | None:
    debit = round(lg.fair_mid() - sh.fair_mid(), 2)
    width = abs(sh.strike - lg.strike)
    if debit <= 0.05 or debit >= width:
        return None
    rr = (width - debit) / debit
    if rr < rules.min_reward_risk:
        return None
    dte = days_to_expiry(lg.expiration, today)
    kind = "Call" if lg.side == "call" else "Put"
    be = lg.strike + debit if lg.side == "call" else lg.strike - debit
    em = analysis.expected_move(ctx.price, ctx.rv, dte)
    needed = abs(be - ctx.price) / ctx.price
    saved = 1 - debit / lg.fair_mid()
    p = rules
    vol_edge = (0.5 + 0.5 * _clip((ratio - p.prefer_spread_above_iv_rv) /
                                  max(p.spread_max_iv_to_realized - p.prefer_spread_above_iv_rv, 0.05))
                if ratio >= p.prefer_spread_above_iv_rv else 0.3)
    target_dist = abs(sh.strike - ctx.price) / ctx.price
    parts = {
        "trend": _trend_score(ctx),
        "vol edge": vol_edge,
        "payoff": 0.5 * _clip(rr / 3) + 0.25 * _breakeven_score(needed, em / ctx.price)
                  + 0.25 * _clip(1 - (target_dist / max(em / ctx.price, 1e-6)) / 2),
        "liquidity": _liq_score([lg, sh], rules),
        "dte": _clip(1 - abs(dte - 30) / 20),
        "delta": _clip(1 - abs(abs(lg.delta) - (p.min_delta + p.max_delta) / 2)
                       / max((p.max_delta - p.min_delta) / 2, 1e-6)),
        "market": 0.5,
    }
    score = _weighted(parts, rules.score_weights)
    lv = long_levels(debit, lg.expiration, rules)
    lv.target = round(min(lv.target, width * 0.95), 2)
    tradable = mode != WATCHLIST
    strikes = f"{lg.strike:g}/{sh.strike:g}"
    ev_line, ev_label = _event_line(ctx, lg.expiration)
    max_entry = _max_entry([lg, sh], debit, rules, True)
    worst_sp = max(lg.spread_pct_of_mid() or 99, sh.spread_pct_of_mid() or 99)
    why = _common_lines(ctx, rules, vix, regime)[:1] + [
        f"Volatility: IV {lg.iv:.1%} vs {rules.realized_vol_days}-day realized {ctx.rv:.1%} = {ratio:.2f}x: "
        f"options are {'rich' if ratio >= p.prefer_spread_above_iv_rv else 'fair'}, so sell the "
        f"{sh.strike:g} {kind.lower()} against the {lg.strike:g} to cut the cost by {saved:.0%}",
        f"Payoff: risk {_money(debit * 100)} per spread to make up to {_money((width - debit) * 100)} "
        f"({rr:.1f}x) if {ctx.sym} is {'above' if lg.side == 'call' else 'below'} {sh.strike:g} at expiry; "
        f"breakeven {be:.2f} ({(be / ctx.price - 1):+.1%}); 1-s.d. expected move +/-{em / ctx.price:.1%}",
        ev_line,
        f"Liquidity: worst leg bid/ask {worst_sp:.1f}% of mid; open interest "
        f"{min(lg.open_interest, sh.open_interest):,}; volume {min(lg.volume, sh.volume):,}",
        _common_lines(ctx, rules, vix, regime)[1],
    ]

    def build(n: int, max_loss: float) -> Idea:
        order = (f"Buy to Open {n} {lg.underlying} {fmt_exp(lg.expiration)} {strikes} {kind} Debit Spread, "
                 f"Limit debit ${debit:.2f}, Day (Buy {lg.strike:g} {kind} / Sell {sh.strike:g} {kind})"
                 if tradable else
                 "Reference only: delayed data, not a tradable price. Get a live quote in Fidelity.")
        return Idea(
            key=f"{lg.symbol}/{sh.symbol}", strategy=f"{lg.side}_debit_spread", underlying=lg.underlying,
            side=lg.side, expiration=lg.expiration, dte=dte,
            legs=[{"action": "BUY", "symbol": lg.symbol, "side": lg.side, "strike": lg.strike},
                  {"action": "SELL", "symbol": sh.symbol, "side": sh.side, "strike": sh.strike}],
            limit_price=debit, contracts=n, max_loss=max_loss,
            target_price=lv.target, stop_price=lv.stop, time_exit_date=lv.time_exit_date,
            delta=lg.delta, iv_to_realized=round(ratio, 2), spread_pct=round(worst_sp, 2),
            open_interest=min(lg.open_interest, sh.open_interest), volume=min(lg.volume, sh.volume),
            score=score, why=why, order_text=order, quote_time=min(lg.updated, sh.updated),
            tradable=tradable, underlying_price=ctx.price,
            strategy_label=f"{kind} debit spread", asset_type="ETF" if ctx.etf else "Single stock",
            earnings=ev_label,
            timing=_timing(mode, debit, max_entry, lv, "(spread value)", ctx, lg.expiration),
            max_entry=max_entry, max_profit=round((width - debit) * 100 * n, 2), breakeven=round(be, 2),
            expected_move=round(em, 2), reward_risk=round(rr, 2),
        )

    return Candidate(score, f"{lg.symbol}/{sh.symbol}", lg.underlying, f"{lg.side}_debit_spread",
                     debit, None, build, parts=parts, bias=ctx.side)


# ---- optional credit spreads (off by default) -------------------------------------------
_SEEN_LOCK = threading.Lock()


def _add_seen(res, n: int) -> None:
    with _SEEN_LOCK:
        res.contracts_seen += n


def _credit_spread_candidates(provider, ctx, mode, rules, today, now, max_age, counts, res, vix, regime):
    """Bullish trend -> put credit spread; bearish -> call credit spread."""
    cs = rules.credit_spreads
    side = "put" if ctx.side == "call" else "call"
    targets = [t for t in rules.chain_dte_targets if cs.min_dte <= t <= cs.max_dte] or [cs.min_dte, cs.max_dte]
    chain = provider.chain(ctx.sym, side, targets, (0.02, min(0.99, cs.short_delta_max + 0.02)))
    _add_seen(res, len(chain))
    by_key = {(c.expiration, round(c.strike, 2)): c for c in chain}
    local: Counter = Counter()
    out = []
    for short in chain:
        reason = F.check_credit_short_leg(short, rules, side, today, now, max_age)
        if reason:
            local[reason] += 1
            continue
        if _event_blocks(ctx, short.expiration, rules):
            local[F.F_EVENT] += 1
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
        out.append(_credit_candidate(short, wing, credit, side, ctx, mode, rules, today, vix, regime))
    for k, v in local.items():
        counts["credit spread: " + k] += v
    return out


def _credit_candidate(short, wing, credit, side, ctx, mode, rules, today, vix, regime):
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
        "liquidity": _liq_score([short, wing], rules),
        "dte": _clip(1 - abs(dte - 35) / 15),
        "trend": _trend_score(ctx),
    }
    score = _weighted(parts, _CREDIT_WEIGHTS)
    strikes = f"{short.strike:g}/{wing.strike:g}"
    ev_line, ev_label = _event_line(ctx, short.expiration)
    why = _common_lines(ctx, rules, vix, regime)[:1] + [
        f"Sell {kind.lower()}s on the side the trend is moving away from: short delta "
        f"{abs(short.delta):.2f}",
        f"Credit ${credit:.2f} on ${cs.width:g} wide = {credit / cs.width:.0%} of width; "
        f"max loss {_money((cs.width - credit) * 100)} per spread",
        ev_line,
        f"Worst leg spread {worst_sp:.1f}% of mid",
        _common_lines(ctx, rules, vix, regime)[1],
    ]

    def build(n: int, max_loss: float) -> Idea:
        order = (f"Sell to Open {n} {short.underlying} {fmt_exp(short.expiration)} {strikes} "
                 f"{kind} Credit Spread, Limit credit ${credit:.2f}, Day "
                 f"(Sell {short.strike:g} {kind} / Buy {wing.strike:g} {kind})" if tradable else
                 "Reference only: delayed data, not a tradable price. Get a live quote in Fidelity.")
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
            quote_time=min(short.updated, wing.updated), tradable=tradable, underlying_price=ctx.price,
            strategy_label=f"{kind} credit spread", asset_type="ETF" if ctx.etf else "Single stock",
            earnings=ev_label,
            timing=_timing(mode, credit, credit, lv, "(cost to close)", ctx, short.expiration),
            max_entry=None, max_profit=round(credit * 100 * n, 2), reward_risk=round(credit / (cs.width - credit), 2),
        )

    return Candidate(score, f"{short.symbol}/{wing.symbol}", short.underlying, f"{side}_credit_spread",
                     credit, float(cs.width), build, parts=parts, bias=ctx.side)


_CREDIT_WEIGHTS = {"credit/width": 30, "delta": 15, "liquidity": 20, "dte": 10, "trend": 25}


# ---- market & sector context ------------------------------------------------------------
_TREND_WORD = {"call": "uptrend", "put": "downtrend", None: "no clear trend"}


def _market_context(provider, rules, now, today, max_age, res, candidates) -> dict:
    """Trend of SPY/QQQ/IWM and of each idea's sector ETF. Reuses this scan's data;
    fetches (price + candles, ~2 credits each) only the context symbols not in the universe."""
    need = set(sectors.INDEX_ETFS)
    need |= {s for c in candidates if (s := sectors.sector_for(c.symbol))}
    context: dict[str, dict] = {}
    for sym in sorted(need):
        if sym in res.symbols and "direction" in res.symbols[sym]:
            context[sym] = res.symbols[sym]
            continue
        if provider.stats.credits >= rules.max_credits_per_scan:
            continue
        info = {"symbol": sym}
        try:
            _trend_info(sym, provider, rules, now, today, max_age, info)
        except DataError:
            continue
        info.pop("price_time_dt", None)
        context[sym] = info
    dirs = {s: i.get("direction") for s, i in context.items() if "direction" in i}

    trended = [i.get("direction") for i in res.symbols.values() if "direction" in i]
    up, down = trended.count("call"), trended.count("put")
    spy = dirs.get(sectors.MARKET, "unknown")
    if spy == "call" and up > down and up >= 1.5 * down and res.vix_regime != "high":
        tone = "Leaning bullish"
    elif spy == "put" and down > up and down >= 1.5 * up:
        tone = "Leaning bearish"
    else:
        tone = "Mixed / choppy"
    spy_word = _TREND_WORD.get(spy, "unknown") if spy != "unknown" else "unknown"
    vix_txt = f"VIX {res.vix.value:.1f} ({res.vix_regime})" if res.vix else "no VIX"
    res.market = {
        "tone": tone,
        "tone_detail": (f"S&P 500 (SPY) {spy_word}; {up} of {len(trended)} names in uptrends, "
                        f"{down} in downtrends; {vix_txt}."),
        "breadth": {"up": up, "down": down, "flat": len(trended) - up - down, "total": len(trended)},
        "indices": [_ctx_row(s, context.get(s)) for s in sectors.INDEX_ETFS],
        "sectors": [_ctx_row(s, context.get(s)) for s in sorted(context)
                    if s in sectors.SECTOR_NAMES],
    }
    return dirs


def _ctx_row(sym: str, info: dict | None) -> dict:
    info = info or {}
    d = info.get("direction", "unknown") if "direction" in info else "unknown"
    return {"symbol": sym, "name": sectors.SECTOR_NAMES.get(sym, ""), "price": info.get("price"),
            "chg1d": info.get("chg1d"), "ret20": info.get("ret20"),
            "trend": {"call": "up", "put": "down", None: "flat"}.get(d, "unknown")}


def _alignment(bias: str, sym: str, dirs: dict, res) -> dict:
    """1 = market/sector trend agrees with the trade, 0 = against it, 0.5 = flat/unknown."""
    want = "up" if bias == "call" else "down"

    def grade(direction):
        if direction is None or direction == "unknown":
            return 0.5, "no clear trend" if direction is None else "unknown"
        if direction == bias:
            return 1.0, f"{_TREND_WORD[direction]}, with the trade"
        return 0.0, f"{_TREND_WORD[direction]}, AGAINST the trade"

    lines, grades = [], []
    if sym != sectors.MARKET:
        g, txt = grade(dirs.get(sectors.MARKET, "unknown"))
        grades.append(g)
        lines.append(f"S&P 500 (SPY): {txt}")
    sec = sectors.sector_for(sym)
    if sec:
        g, txt = grade(dirs.get(sec, "unknown"))
        grades.append(g)
        lines.append(f"Sector {sectors.SECTOR_NAMES.get(sec, sec)} ({sec}): {txt}")
    score = sum(grades) / len(grades) if grades else 1.0
    return {"score": round(score, 2), "lines": lines, "sector": sec or "", "want": want,
            "label": "with you" if score >= 0.75 else "against you" if score <= 0.25 else "mixed"}


def _attach_news(provider, rules, today, res) -> None:
    """A few recent headlines per idea (1 credit per symbol; providers cache). Display only:
    news never changes the score."""
    if not (rules.news_enabled and rules.news_items > 0 and res.ideas and hasattr(provider, "news")):
        return
    syms = sorted({i.underlying for i in res.ideas})
    found, errors = {}, []
    with ThreadPoolExecutor(max_workers=min(rules.workers, 4)) as pool:
        futs = {pool.submit(provider.news, s, rules.news_items, rules.news_lookback_days, today): s
                for s in syms}
        for f in as_completed(futs):
            try:
                found[futs[f]] = f.result() or []
            except DataError as e:
                errors.append(str(e))
    for i in res.ideas:
        i.news = found.get(i.underlying, [])
    if errors:
        res.notes.append(f"News not available for {len(errors)} name(s): {errors[0]}")
