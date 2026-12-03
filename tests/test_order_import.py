import unittest
from datetime import date

from scout.order_import import parse_orders


def one(text):
    out = parse_orders(text)
    assert len(out) == 1, [o.to_json() for o in out]
    return out[0]


class OrderImportTests(unittest.TestCase):
    def test_app_order_text_single(self):
        o = one("Buy to Open 3 AVGO Jan 08 2027 22.5 Put, Limit $0.65, Day")
        self.assertEqual((o.underlying, o.expiration, o.qty, o.effect), ("AVGO", date(2027, 1, 8), 3, "open"))
        self.assertEqual(o.legs, [{"action": "BUY", "side": "put", "strike": 22.5}])
        self.assertEqual((o.price, o.price_kind), (0.65, "limit"))
        self.assertTrue(o.warnings)                       # limit, not fill: flagged

    def test_app_order_text_spread(self):
        o = one("Buy to Open 3 QCOM Dec 25 2026 63/60 Put Debit Spread, Limit debit $0.82, Day")
        self.assertEqual([(l["action"], l["strike"]) for l in o.legs], [("BUY", 63.0), ("SELL", 60.0)])
        self.assertEqual(o.price, 0.82)

    def test_broker_order_lines_with_fill_and_date(self):
        o = one("12/03/2026 10:42 AM\nBuy To Open 3 Contracts AVGO Jan 08 2027 $22.50 Put\n"
                "Limit at $0.66 Day\nFilled at $0.65")
        self.assertEqual((o.price, o.price_kind, o.traded_on), (0.65, "fill", date(2026, 12, 3)))

    def test_multi_leg_order(self):
        o = one("Buy To Open 3 QCOM Dec 25 2026 $63 Put / Sell To Open 3 QCOM Dec 25 2026 $60 Put Filled at $0.80")
        self.assertEqual(len(o.legs), 2)
        self.assertEqual((o.qty, o.price), (3, 0.80))

    def test_two_orders_and_close(self):
        out = parse_orders("Buy To Open 2 Contracts NVDA Dec 18 2026 $180 Call Filled at $4.10\n"
                           "Sell To Close 1 Contracts AVGO Jan 08 2027 $22.50 Put Filled at $0.90 12/10/2026")
        self.assertEqual([(o.underlying, o.effect, o.qty) for o in out], [("NVDA", "open", 2), ("AVGO", "close", 1)])

    def test_cancelled_is_skipped(self):
        o = one("Buy To Open 3 AVGO Jan 08 2027 $22.50 Put Limit $0.60 Cancelled")
        self.assertIn("cancelled", o.error)

    def test_occ_symbol(self):
        o = one("bought 2 SPY261218C00740000 @ 3.15")
        self.assertEqual((o.underlying, o.legs[0]["strike"], o.qty, o.price, o.effect), ("SPY", 740.0, 2, 3.15, None))

    def test_fidelity_history_csv(self):
        csv_text = (
            "Run Date,Action,Symbol,Description,Type,Quantity,Price ($),Commission ($),Fees ($),Accrued Interest ($),Amount ($),Settlement Date\n"
            "12/03/2026,YOU BOUGHT OPENING TRANSACTION PUT (QCOM) QUALCOMM INC DEC 25 26 $63 (100 SHS) (Cash), -QCOM261225P63,"
            "PUT (QCOM) QUALCOMM INC DEC 25 26 $63 (100 SHS),Cash,3,1.40,,0.06,,-420.06,12/04/2026\n"
            "12/03/2026,YOU SOLD OPENING TRANSACTION PUT (QCOM) QUALCOMM INC DEC 25 26 $60 (100 SHS) (Cash), -QCOM261225P60,"
            "PUT (QCOM) QUALCOMM INC DEC 25 26 $60 (100 SHS),Cash,-3,0.58,,0.06,,173.94,12/04/2026\n"
            "12/05/2026,EXPIRED PUT (XYZ) XYZ CORP DEC 05 26 $10 (100 SHS), -XYZ261205P10,,Cash,2,,,,,,\n"
            "12/04/2026,YOU BOUGHT AAPL,AAPL,APPLE INC,Cash,10,190.00,,,,-1900,12/05/2026\n")
        out = parse_orders(csv_text)
        self.assertEqual(len(out), 2)                    # stock row ignored
        spread, expired = out
        self.assertEqual((spread.qty, spread.price, spread.fees, spread.effect), (3, 0.82, 0.12, "open"))
        self.assertEqual({(l["action"], l["strike"]) for l in spread.legs}, {("BUY", 63.0), ("SELL", 60.0)})
        self.assertEqual((expired.effect, expired.price, expired.traded_on), ("close", 0.0, date(2026, 12, 5)))

    def test_nothing_found(self):
        self.assertEqual(parse_orders("hello world\nno orders here"), [])


if __name__ == "__main__":
    unittest.main()
