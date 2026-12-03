import math
import unittest

from scout import analysis


class AnalysisTests(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(analysis.sma([1, 2, 3, 4], 2), 3.5)
        self.assertIsNone(analysis.sma([1, 2], 3))

    def test_realized_vol_constant_growth_is_zero(self):
        closes = [100 * 1.01 ** i for i in range(30)]
        self.assertAlmostEqual(analysis.realized_vol(closes, 20), 0.0, places=9)

    def test_realized_vol_alternating(self):
        closes = [100.0]
        for i in range(21):
            closes.append(closes[-1] * (1.01 if i % 2 == 0 else 1 / 1.01))
        rv = analysis.realized_vol(closes, 20)
        self.assertGreater(rv, 0.15)
        self.assertLess(rv, 0.17)   # ~1% daily ~ 15.9% annualised
        self.assertIsNone(analysis.realized_vol(closes[:10], 20))

    def test_direction(self):
        self.assertEqual(analysis.direction(105, 102, 100), "call")
        self.assertEqual(analysis.direction(95, 98, 100), "put")
        self.assertIsNone(analysis.direction(101, 102, 100))   # price below SMA20 in uptrend
        self.assertIsNone(analysis.direction(105, 99, 100))
        self.assertIsNone(analysis.direction(None, 1, 2))

    def test_vix_regime(self):
        self.assertEqual(analysis.vix_regime(14.99), "low")
        self.assertEqual(analysis.vix_regime(15), "normal")
        self.assertEqual(analysis.vix_regime(25), "normal")
        self.assertEqual(analysis.vix_regime(25.01), "high")
        self.assertIsNone(analysis.vix_regime(None))


if __name__ == "__main__":
    unittest.main()
