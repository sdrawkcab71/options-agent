import unittest
from datetime import datetime, timedelta

from scout import filters as F
from scout.clock import NY
from scout.models import Candles, FetchStats, PriceQuote, VixReading
from scout.providers.base import DataError
from scout.scanner import LIVE, WATCHLIST, run_scan
from tests.helpers import NOW, TODAY, contract, rules


class FakeProvider:
    name = "fake"
    synthetic = False

    def __init__(self, chain=None, price_age_min=1, trend="up", market_open=True):
        self.stats = FetchStats()
        self._chain = chain or []
        self.price_age_min = price_age_min
        self.trend = trend
        self._open = market_open
        self.chain_calls = 0

    def begin_scan(self):
        self.stats = FetchStats()

    def _closes(self):
        step = 0.003 if self.trend == "up" else -0.003 if self.trend == "down" else 0.0
        out, p = [], 100.0
        for i in range(80):
            p *= 1 + step + (0.006 if i % 2 else -0.006)
            out.append(p)
        return out

    def daily_candles(self, symbol, countback):
        closes = self._closes()
        dates = [TODAY - timedelta(days=80 - i) for i in range(80)]
        return Candles(dates=dates, closes=closes)

    def price(self, symbol):
        last = self._closes()[-1]
        bump = {"up": 1.01, "down": 0.99, "flat": 1.0}[self.trend]
        return PriceQuote(price=last * bump, updated=NOW - timedelta(minutes=self.price_age_min))

    def chain(self, symbol, side, dte_targets, delta_range):
        self.chain_calls += 1
        return [c for c in self._chain if c.underlying == symbol and c.side == side]

    def option_quote(self, occ):
        return None

    def market_open(self, day):
        return self._open


class FakeVix:
    def __init__(self, value=18.0, age_min=5, fail=False):
        self.value, self.age_min, self.fail = value, age_min, fail

    def vix(self, want_intraday):
        if self.fail:
            raise DataError("unreachable")
        return VixReading(self.value, NOW - timedelta(minutes=self.age_min), "fake")


def cheap(sym="SPY", strike=600, days=30, **kw):
    """A contract that passes every filter and fits the $250 risk budget."""
    occ = f"{sym}{strike}{days}{kw.get('side', 'call')}"
    base = dict(symbol=occ, underlying=sym, strike=strike, bid=1.00, ask=1.04,
                expiration=TODAY + timedelta(days=days), iv=0.12)
    base.update(kw)
    return contract(**base)


def scan(provider, vix=None, mode=LIVE, **rule_kw):
    return run_scan(mode, provider, vix or FakeVix(), rules(**rule_kw), 0.0, now=NOW)


class ScannerTests(unittest.TestCase):
    def test_happy_path_one_idea_not_padded(self):
        res = scan(FakeProvider([cheap()]))
        self.assertEqual(res.errors, [])
        self.assertEqual(len(res.ideas), 1)          # never padded to 5
        idea = res.ideas[0]
        self.assertEqual(idea.contracts, 2)           # $102 each within $250
        self.assertEqual(idea.max_loss, 204.0)
        self.assertTrue(idea.order_text.startswith("Buy to Open 2 SPY"))
        self.assertIn("Limit $1.02", idea.order_text)

    def test_no_vix_no_ideas(self):
        p = FakeProvider([cheap()])
        res = scan(p, FakeVix(fail=True))
        self.assertEqual(res.ideas, [])
        self.assertTrue(any("No VIX" in e for e in res.errors))
        self.assertEqual(p.chain_calls, 0)

    def test_stale_vix_in_live_mode_no_ideas(self):
        res = scan(FakeProvider([cheap()]), FakeVix(age_min=31))
        self.assertEqual(res.ideas, [])
        self.assertTrue(any("stale" in e for e in res.errors))

    def test_high_vix_blocks_long_options(self):
        res = scan(FakeProvider([cheap()]), FakeVix(value=30.5))
        self.assertEqual(res.ideas, [])
        self.assertTrue(any("no new outright long options" in n for n in res.notes))
        self.assertEqual(res.vix_regime, "high")

    def test_stale_underlying_price_skips_symbol(self):
        res = scan(FakeProvider([cheap()], price_age_min=25))
        self.assertEqual(res.ideas, [])
        self.assertTrue(any("stale" in e for e in res.errors))

    def test_no_trend_no_chain_request(self):
        p = FakeProvider([cheap()], trend="flat")
        res = scan(p)
        self.assertEqual(res.ideas, [])
        self.assertEqual(p.chain_calls, 0)

    def test_downtrend_gives_puts_only(self):
        puts = [cheap(side="put", delta=-0.45, strike=590)]
        res = scan(FakeProvider(puts + [cheap()], trend="down"))
        self.assertEqual([i.side for i in res.ideas], ["put"])

    def test_market_closed_live(self):
        res = scan(FakeProvider([cheap()], market_open=False))
        self.assertEqual(res.ideas, [])
        self.assertTrue(any("Market closed" in n for n in res.notes))

    def test_caps_per_symbol_and_top5(self):
        chain = []
        for sym in ("SPY", "QQQ", "IWM", "DIA"):
            for k in range(4):
                chain.append(cheap(sym=sym, strike=600 + k, bid=0.50, ask=0.52))
        res = scan(FakeProvider(chain), symbols=["SPY", "QQQ", "IWM", "DIA"], account_size=1_000_000,
                   max_ideas=5, max_per_symbol=2)
        self.assertEqual(len(res.ideas), 5)
        per = {}
        for i in res.ideas:
            per[i.underlying] = per.get(i.underlying, 0) + 1
        self.assertTrue(all(v <= 2 for v in per.values()))
        self.assertGreater(res.rejections.get(F.F_SYMBOL_CAP, 0) + res.rejections.get(F.F_TOP_N, 0), 0)

    def test_total_risk_cap_uses_logged_positions(self):
        chain = [cheap(sym=s, strike=600, bid=2.40, ask=2.44) for s in ("SPY", "QQQ", "IWM")]
        r = rules(symbols=["SPY", "QQQ", "IWM"], max_total_open_risk_pct=2.0)   # $500 total
        # ideas are a menu: each is sized on its own, with a note if taking all exceeds the cap
        res = run_scan(LIVE, FakeProvider(chain), FakeVix(), r, 0.0, now=NOW)
        self.assertEqual(len(res.ideas), 3)
        self.assertTrue(any("together would risk" in n for n in res.notes))
        # logged open risk of $400 leaves $100: nothing at $242 fits
        res = run_scan(LIVE, FakeProvider(chain), FakeVix(), r, 400.0, now=NOW)
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_TOTAL_RISK), 3)

    def test_too_expensive_explained(self):
        res = scan(FakeProvider([cheap(bid=9.0, ask=9.2)]))
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_SIZE), 1)
        self.assertTrue(any("per-trade limit" in n for n in res.notes))

    def test_watchlist_labels_not_tradable(self):
        old = cheap(updated=NOW - timedelta(days=2))
        p = FakeProvider([old], price_age_min=2 * 1440)
        res = scan(p, FakeVix(age_min=2 * 1440), mode=WATCHLIST)
        self.assertEqual(len(res.ideas), 1)
        self.assertFalse(res.ideas[0].tradable)
        self.assertIn("not a tradable price", res.ideas[0].order_text)

    def test_watchlist_rejects_data_older_than_4_days(self):
        old = cheap(updated=NOW - timedelta(days=5))
        res = scan(FakeProvider([old], price_age_min=60), FakeVix(age_min=60), mode=WATCHLIST)
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_AGE), 1)

    def test_rich_iv_uses_debit_spread(self):
        # IV 0.15 vs realized ~0.097 -> about 1.54x: too rich to buy outright, fine for a spread
        long_leg = cheap(strike=600, delta=0.50, bid=3.00, ask=3.06, iv=0.15, symbol="L")
        short_leg = cheap(strike=606, delta=0.28, bid=1.00, ask=1.04, iv=0.145, symbol="S")
        p = FakeProvider([long_leg, short_leg])
        res = scan(p)
        self.assertEqual(len(res.ideas), 1, res.rejections)
        idea = res.ideas[0]
        self.assertEqual(idea.strategy, "call_debit_spread")
        self.assertAlmostEqual(idea.limit_price, 2.01)
        self.assertEqual(idea.max_loss, 201.0)                     # 1 spread within $250
        self.assertAlmostEqual(idea.reward_risk, round((6 - 2.01) / 2.01, 2))
        self.assertIn("600/606 Call Debit Spread", idea.order_text)
        self.assertTrue(idea.timing)

    def test_premium_too_rich_no_trade(self):
        c = cheap(iv=0.40)        # ~2.9x realized
        res = scan(FakeProvider([c]))
        self.assertEqual(res.ideas, [])

    def test_event_in_term_structure_blocks(self):
        near = cheap(strike=600, days=21, iv=0.12, symbol="N")
        far = cheap(strike=600, days=30, iv=0.30, symbol="F")     # big forward-vol bump
        res = scan(FakeProvider([near, far]), avoid_earnings=True)
        self.assertEqual([i.key for i in res.ideas], ["N"])
        self.assertEqual(res.rejections.get(F.F_EVENT), 1)

    def test_known_earnings_before_expiry_blocks(self):
        p = FakeProvider([cheap(sym="AAPL", symbol="X")])
        p.earnings = lambda sym, today: TODAY + timedelta(days=10)
        res = scan(p, symbols=["AAPL"], etfs=[])
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_EVENT), 1)

    def test_stretched_trend_is_not_chased(self):
        res = scan(FakeProvider([cheap()]), max_extension=0.1)
        self.assertEqual(res.ideas, [])
        self.assertIn("stretched", res.symbols["SPY"]["status"])

    def test_credit_budget_stops_chain_fetches(self):
        p = FakeProvider([cheap()])
        p.begin_scan = lambda: None
        p.stats.credits = 10_000
        res = scan(p, max_credits_per_scan=100)
        self.assertEqual(p.chain_calls, 0)
        self.assertTrue(any("Credit budget" in n for n in res.notes))

    def test_logged_position_not_recommended_again(self):
        c = cheap()
        res = run_scan(LIVE, FakeProvider([c]), FakeVix(), rules(), 0.0, now=NOW, held_keys={c.symbol})
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_HELD), 1)

    def test_score_weights_from_settings(self):
        # only delta counts: delta 0.45 vs the 0.475 middle of 0.35-0.60 -> 0.8 -> 80
        w0 = dict(w_trend=0, w_vol_edge=0, w_payoff=0, w_liquidity=0, w_dte=0, w_market=0)
        res = scan(FakeProvider([cheap()]), w_delta=10, **w0)
        self.assertEqual(res.ideas[0].score, 80.0)
        self.assertEqual({k for k, w in res.ideas[0].score_weights.items() if w}, {"delta"})
        self.assertIn("market", res.ideas[0].score_parts)

    def test_market_and_sector_alignment(self):
        p = FakeProvider([cheap(sym="AAPL", symbol="A")])
        w0 = dict(w_trend=0, w_vol_edge=0, w_payoff=0, w_liquidity=0, w_dte=0, w_delta=0)
        res = scan(p, symbols=["AAPL"], etfs=[], w_market=10, **w0)
        idea = res.ideas[0]
        self.assertEqual(idea.market["label"], "with you")          # SPY and XLK up, call idea
        self.assertEqual(idea.score, 100.0)
        self.assertEqual(idea.market["sector"], "XLK")
        self.assertEqual(res.market["tone"], "Leaning bullish")
        self.assertEqual([i["symbol"] for i in res.market["indices"]], ["SPY", "QQQ", "IWM"])
        self.assertEqual(res.market["indices"][0]["trend"], "up")

    def test_news_attached_but_not_scored(self):
        p = FakeProvider([cheap()])
        p.news = lambda sym, n, days, today: [{"headline": "h", "url": "", "published": None, "source": ""}]
        res = scan(p)
        self.assertEqual(res.ideas[0].news[0]["headline"], "h")
        p2 = FakeProvider([cheap()])

        def boom(*a):
            raise DataError("402 nope")
        p2.news = boom
        res2 = scan(p2)
        self.assertEqual(res2.ideas[0].score, res.ideas[0].score)
        self.assertTrue(any("News not available" in n for n in res2.notes))

    def test_held_option_symbol_blocks_spread_using_it(self):
        long_leg = cheap(strike=600, delta=0.50, bid=3.00, ask=3.06, iv=0.15, symbol="L")
        short_leg = cheap(strike=606, delta=0.28, bid=1.00, ask=1.04, iv=0.145, symbol="S")
        res = run_scan(LIVE, FakeProvider([long_leg, short_leg]), FakeVix(), rules(), 0.0, now=NOW,
                       held_keys={"L"})
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_HELD), 1)

    def test_credit_spread_pipeline(self):
        exp_days = 30
        short = cheap(side="put", strike=580, delta=-0.15, bid=1.50, ask=1.56, days=exp_days)
        wing = cheap(side="put", strike=575, delta=-0.10, bid=0.95, ask=1.01, days=exp_days)
        p = FakeProvider([short, wing])
        r = rules(account_size=100000)
        r.credit_spreads.enabled = True
        res = run_scan(LIVE, p, FakeVix(), r, 0.0, now=NOW)
        spreads = [i for i in res.ideas if i.strategy == "put_credit_spread"]
        self.assertEqual(len(spreads), 1)
        s = spreads[0]
        self.assertAlmostEqual(s.limit_price, 0.55)
        self.assertEqual(s.contracts, 2)                 # $445 max loss each, $1,000 budget
        self.assertEqual(s.max_loss, 890.0)
        self.assertIn("580/575 Put Credit Spread", s.order_text)


if __name__ == "__main__":
    unittest.main()
