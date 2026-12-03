import unittest
from collections import Counter
from datetime import timedelta

from scout import filters as F
from tests.helpers import NOW, TODAY, contract, rules

RV = 0.14  # 20-day realized vol used by most tests; contract iv 0.16 -> 1.14x


def check(c, **rule_overrides):
    return F.check_long(c, rules(**rule_overrides), "call", TODAY, NOW, RV, 20)


class LongFilterTests(unittest.TestCase):
    def test_good_contract_passes(self):
        self.assertIsNone(check(contract()))

    def test_wrong_side(self):
        self.assertEqual(check(contract(side="put", delta=-0.45)), F.F_SIDE)

    def test_dte_bounds_inclusive(self):
        self.assertIsNone(check(contract(expiration=TODAY + timedelta(days=14))))
        self.assertIsNone(check(contract(expiration=TODAY + timedelta(days=45))))
        self.assertEqual(check(contract(expiration=TODAY + timedelta(days=13))), F.F_DTE)
        self.assertEqual(check(contract(expiration=TODAY + timedelta(days=46))), F.F_DTE)

    def test_zero_dte_never_passes(self):
        self.assertEqual(check(contract(expiration=TODAY)), F.F_DTE)

    def test_delta_bounds_and_put_sign(self):
        self.assertIsNone(check(contract(delta=0.35)))
        self.assertIsNone(check(contract(delta=0.60)))
        self.assertEqual(check(contract(delta=0.34)), F.F_DELTA)
        self.assertEqual(check(contract(delta=0.61)), F.F_DELTA)
        self.assertEqual(check(contract(delta=None)), F.F_DELTA)
        put = contract(side="put", delta=-0.40)
        self.assertIsNone(F.check_long(put, rules(), "put", TODAY, NOW, RV, 20))

    def test_missing_quote(self):
        self.assertEqual(check(contract(bid=None)), F.F_NO_QUOTE)
        self.assertEqual(check(contract(bid=0.0)), F.F_NO_QUOTE)

    def test_quote_age(self):
        self.assertIsNone(check(contract(updated=NOW - timedelta(minutes=20))))
        self.assertEqual(check(contract(updated=NOW - timedelta(minutes=21))), F.F_AGE)
        self.assertEqual(check(contract(updated=None)), F.F_AGE)

    def test_open_interest_and_volume(self):
        self.assertIsNone(check(contract(open_interest=500, volume=100)))
        self.assertEqual(check(contract(open_interest=499)), F.F_OI)
        self.assertEqual(check(contract(volume=99)), F.F_VOL)
        self.assertEqual(check(contract(volume=None)), F.F_VOL)

    def test_spread_pct_of_mid(self):
        # 8% of mid exactly passes: bid 4.80 ask 5.20 -> 0.40 / 5.00 = 8%
        self.assertIsNone(check(contract(bid=4.80, ask=5.20)))
        self.assertEqual(check(contract(bid=4.79, ask=5.21)), F.F_SPREAD)

    def test_iv_to_realized(self):
        self.assertIsNone(check(contract(iv=0.14 * 1.4)))
        self.assertEqual(check(contract(iv=0.14 * 1.41)), F.F_IVRV)
        self.assertEqual(check(contract(iv=None)), F.F_IVRV)
        self.assertEqual(F.check_long(contract(), rules(), "call", TODAY, NOW, None, 20), F.F_IVRV)

    def test_first_failure_counted_once(self):
        counts = Counter()
        bad = contract(open_interest=1, volume=1, bid=1, ask=9)  # fails OI first
        kept = F.filter_long([contract(), bad, contract(delta=0.9)], rules(), "call",
                             TODAY, NOW, RV, 20, counts)
        self.assertEqual(len(kept), 1)
        self.assertEqual(counts, Counter({F.F_OI: 1, F.F_DELTA: 1}))
        self.assertEqual(sum(counts.values()) + len(kept), 3)

    def test_watchlist_age_window(self):
        old = contract(updated=NOW - timedelta(days=3))
        self.assertIsNone(F.check_long(old, rules(), "call", TODAY, NOW, RV, 4 * 1440))
        older = contract(updated=NOW - timedelta(days=5))
        self.assertEqual(F.check_long(older, rules(), "call", TODAY, NOW, RV, 4 * 1440), F.F_AGE)


class CreditLegTests(unittest.TestCase):
    def test_short_leg_delta_window(self):
        r = rules()
        ok = contract(side="put", delta=-0.15, expiration=TODAY + timedelta(days=30))
        self.assertIsNone(F.check_credit_short_leg(ok, r, "put", TODAY, NOW, 20))
        far = contract(side="put", delta=-0.25)
        self.assertEqual(F.check_credit_short_leg(far, r, "put", TODAY, NOW, 20), F.F_DELTA)
        short_dte = contract(side="put", delta=-0.15, expiration=TODAY + timedelta(days=20))
        self.assertEqual(F.check_credit_short_leg(short_dte, r, "put", TODAY, NOW, 20), F.F_DTE)


if __name__ == "__main__":
    unittest.main()
