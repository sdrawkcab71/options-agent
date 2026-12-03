import unittest

from scout.sizing import credit_spread_size, long_option_size
from tests.helpers import rules


class LongSizingTests(unittest.TestCase):
    def test_premium_basis_default(self):
        r = rules()  # $25,000, 1% = $250 per trade
        s = long_option_size(1.20, r)  # $120 per contract
        self.assertEqual(s.contracts, 2)
        self.assertEqual(s.max_loss, 240.0)

    def test_exactly_at_limit(self):
        s = long_option_size(2.50, rules())
        self.assertEqual(s.contracts, 1)
        self.assertEqual(s.max_loss, 250.0)

    def test_too_expensive_gives_zero(self):
        s = long_option_size(2.51, rules())
        self.assertEqual(s.contracts, 0)
        self.assertIn("per-trade", s.reason)

    def test_stop_basis_allows_more_but_max_loss_is_full_premium(self):
        r = rules(risk_basis="stop")      # risk = premium x 35%
        s = long_option_size(5.00, r)     # $500 premium, $175 risk
        self.assertEqual(s.contracts, 1)
        self.assertEqual(s.max_loss, 500.0)

    def test_total_open_risk_cap(self):
        r = rules()                       # total cap $1,250
        s = long_option_size(1.00, r, open_risk=1200)   # $50 left
        self.assertEqual(s.contracts, 0)
        self.assertIn("total open risk", s.reason)
        s = long_option_size(0.40, r, open_risk=1200)   # $40 each -> 1
        self.assertEqual(s.contracts, 1)

    def test_bad_price(self):
        self.assertEqual(long_option_size(0, rules()).contracts, 0)

    def test_account_size_scales(self):
        s = long_option_size(2.00, rules(account_size=100000))  # $1,000 per trade
        self.assertEqual(s.contracts, 5)


class SpreadSizingTests(unittest.TestCase):
    def test_spread_max_loss(self):
        r = rules(account_size=100000)    # $1,000 per trade
        s = credit_spread_size(1.00, 5, r)   # max loss $400 each
        self.assertEqual(s.contracts, 2)
        self.assertEqual(s.max_loss, 800.0)

    def test_spread_too_big_for_small_account(self):
        self.assertEqual(credit_spread_size(1.00, 5, rules()).contracts, 0)

    def test_invalid_credit(self):
        self.assertEqual(credit_spread_size(5.0, 5, rules()).contracts, 0)
        self.assertEqual(credit_spread_size(0, 5, rules()).contracts, 0)


if __name__ == "__main__":
    unittest.main()
