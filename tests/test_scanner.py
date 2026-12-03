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
        self.assertTrue(any("no new long options" in n for n in res.notes))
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
        res = scan(FakeProvider(chain), symbols=["SPY", "QQQ", "IWM", "DIA"], account_size=1_000_000)
        self.assertEqual(len(res.ideas), 5)
        per = {}
        for i in res.ideas:
            per[i.underlying] = per.get(i.underlying, 0) + 1
        self.assertTrue(all(v <= 2 for v in per.values()))
        self.assertGreater(res.rejections.get(F.F_SYMBOL_CAP, 0) + res.rejections.get(F.F_TOP_N, 0), 0)

    def test_total_risk_cap_limits_ideas(self):
        chain = [cheap(sym=s, strike=600, bid=2.40, ask=2.44) for s in ("SPY", "QQQ", "IWM")]
        # $242 each: 1 contract per idea; total cap $500 lets only 2 through
        res = scan(FakeProvider(chain), symbols=["SPY", "QQQ", "IWM"], max_total_open_risk_pct=2.0)
        self.assertEqual(len(res.ideas), 2)
        self.assertEqual(res.rejections.get(F.F_TOTAL_RISK), 1)

    def test_too_expensive_explained(self):
        res = scan(FakeProvider([cheap(bid=9.0, ask=9.2)]))
        self.assertEqual(res.ideas, [])
        self.assertEqual(res.rejections.get(F.F_SIZE), 1)
        self.assertTrue(any("per-trade risk limit" in n for n in res.notes))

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

    def test_logged_position_not_recommended_again(self):
        c = cheap()
        res = run_scan(LIVE, FakeProvider([c]), FakeVix(), rules(), 0.0, now=NOW, held_keys={c.symbol})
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
