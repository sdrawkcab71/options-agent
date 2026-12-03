import unittest
from datetime import date, timedelta

from scout import exits
from scout.positions import check_position
from tests.helpers import NOW, TODAY, contract, rules

EXP = TODAY + timedelta(days=30)


class LongExitTests(unittest.TestCase):
    def test_levels(self):
        lv = exits.long_levels(2.00, EXP, rules())
        self.assertEqual(lv.target, 3.00)
        self.assertEqual(lv.stop, 1.30)
        self.assertEqual(lv.time_exit_date, EXP - timedelta(days=7))

    def ev(self, current, today=TODAY, fresh=True, exp=EXP):
        return exits.evaluate("long_call", 2.00, exp, current, today, rules(), fresh)[0]

    def test_hold_target_stop(self):
        self.assertEqual(self.ev(2.20), exits.HOLD)
        self.assertEqual(self.ev(3.00), exits.TARGET)
        self.assertEqual(self.ev(1.30), exits.STOP)
        self.assertEqual(self.ev(1.31), exits.HOLD)

    def test_time_exit_at_7_dte(self):
        self.assertEqual(self.ev(2.2, today=EXP - timedelta(days=7)), exits.TIME_EXIT)
        self.assertEqual(self.ev(2.2, today=EXP - timedelta(days=8)), exits.HOLD)

    def test_time_exit_even_without_quote(self):
        self.assertEqual(self.ev(None, today=EXP - timedelta(days=3), fresh=False), exits.TIME_EXIT)

    def test_not_monitored_without_fresh_quote(self):
        self.assertEqual(self.ev(None, fresh=False), exits.NOT_MONITORED)
        self.assertEqual(self.ev(5.0, fresh=False), exits.NOT_MONITORED)


class CreditExitTests(unittest.TestCase):
    def ev(self, current, today=TODAY):
        return exits.evaluate("put_credit_spread", 1.00, EXP, current, today, rules(), True)[0]

    def test_levels(self):
        lv = exits.credit_levels(1.00, EXP, rules())
        self.assertEqual(lv.target, 0.50)     # keep 50% of credit
        self.assertEqual(lv.stop, 3.00)       # loss = 200% of credit
        self.assertEqual(lv.time_exit_date, EXP - timedelta(days=10))

    def test_states(self):
        self.assertEqual(self.ev(0.80), exits.HOLD)
        self.assertEqual(self.ev(0.50), exits.TARGET)
        self.assertEqual(self.ev(3.00), exits.STOP)
        self.assertEqual(self.ev(0.8, today=EXP - timedelta(days=10)), exits.TIME_EXIT)


class FakeQuotes:
    def __init__(self, quotes):
        self.quotes = quotes

    def option_quote(self, sym):
        return self.quotes.get(sym)


class PositionCheckTests(unittest.TestCase):
    def pos(self, **kw):
        p = {"strategy": "long_call", "entry": 2.00, "expiration": EXP.isoformat(),
             "legs": [{"action": "BUY", "symbol": "A"}]}
        p.update(kw)
        return p

    def test_fresh_quote_target(self):
        q = FakeQuotes({"A": contract(bid=3.0, ask=3.1)})
        status, _, price = check_position(self.pos(), q, rules(), 20, TODAY, NOW)
        self.assertEqual(status, exits.TARGET)
        self.assertAlmostEqual(price, 3.05)

    def test_stale_quote_not_monitored(self):
        q = FakeQuotes({"A": contract(bid=3.0, ask=3.1, updated=NOW - timedelta(hours=2))})
        status, _, price = check_position(self.pos(), q, rules(), 20, TODAY, NOW)
        self.assertEqual(status, exits.NOT_MONITORED)
        self.assertIsNone(price)

    def test_missing_quote_not_monitored(self):
        status, _, _ = check_position(self.pos(), FakeQuotes({}), rules(), 20, TODAY, NOW)
        self.assertEqual(status, exits.NOT_MONITORED)

    def test_credit_spread_value(self):
        p = self.pos(strategy="put_credit_spread", entry=1.00,
                     legs=[{"action": "SELL", "symbol": "S"}, {"action": "BUY", "symbol": "L"}])
        q = FakeQuotes({"S": contract(bid=0.70, ask=0.74), "L": contract(bid=0.30, ask=0.34)})
        status, _, price = check_position(p, q, rules(), 20, TODAY, NOW)
        self.assertAlmostEqual(price, 0.40)
        self.assertEqual(status, exits.TARGET)


if __name__ == "__main__":
    unittest.main()
