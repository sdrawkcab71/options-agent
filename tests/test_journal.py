import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from scout.journal import JournalError, JournalStore, classify, leg_signature, occ_symbol
from scout.order_import import parse_orders
from tests.helpers import rules

EXP = date(2027, 1, 15)


def leg(action, side, strike):
    return {"action": action, "side": side, "strike": strike}


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.j = JournalStore(Path(self.tmp.name) / "j.db")
        self.r = rules(account_size=5000)

    def tearDown(self):
        self.j.close_db()
        self.tmp.cleanup()

    def add(self, legs, price, n=2, **kw):
        return self.j.add_trade(underlying="AAPL", expiration=EXP, legs=legs, contracts=n, entry=price,
                                rules=self.r, opened_on=date(2026, 12, 1), source="manual", **kw)

    def test_classify(self):
        self.assertEqual(classify([leg("BUY", "call", 200)]), "long_call")
        self.assertEqual(classify([leg("SELL", "put", 200)]), "short_put")
        self.assertEqual(classify([leg("BUY", "call", 200), leg("SELL", "call", 210)]), "call_debit_spread")
        self.assertEqual(classify([leg("SELL", "call", 200), leg("BUY", "call", 210)]), "call_credit_spread")
        self.assertEqual(classify([leg("BUY", "put", 200), leg("SELL", "put", 190)]), "put_debit_spread")
        self.assertEqual(classify([leg("SELL", "put", 200), leg("BUY", "put", 190)]), "put_credit_spread")
        with self.assertRaises(JournalError):
            classify([leg("BUY", "call", 200), leg("BUY", "put", 190)])

    def test_occ_symbol(self):
        self.assertEqual(occ_symbol("AVGO", date(2027, 1, 8), "put", 22.5), "AVGO270108P00022500")

    def test_long_option_pnl_and_risk(self):
        t = self.add([leg("BUY", "call", 200)], 1.50, fees=1.30)
        self.assertEqual((t["max_loss"], t["risk"]), (300.0, 300.0))
        self.assertEqual(self.j.open_risk(), 300.0)
        self.assertIn(t["legs"][0]["symbol"], self.j.held_keys())
        c = self.j.close(t["id"], 2.25, date(2026, 12, 10), fees=1.30)
        self.assertEqual(c["pnl"], round(0.75 * 100 * 2 - 2.60, 2))
        self.assertEqual(self.j.open_risk(), 0.0)
        st = self.j.stats()
        self.assertEqual((st["closed_count"], st["wins"], st["win_rate"]), (1, 1, 1.0))

    def test_credit_spread_math(self):
        t = self.add([leg("SELL", "put", 200), leg("BUY", "put", 195)], 1.20, n=1)
        self.assertEqual(t["strategy"], "put_credit_spread")
        self.assertEqual(t["max_loss"], 380.0)
        c = self.j.close(t["id"], 0.40)
        self.assertEqual(c["pnl"], 80.0)

    def test_partial_close_splits(self):
        t = self.add([leg("BUY", "put", 200)], 2.00, n=3)
        c = self.j.close(t["id"], 3.00, contracts=1)
        self.assertEqual((c["contracts"], c["pnl"], c["closed"]), (1, 100.0, True))
        rest = self.j.get(t["id"])
        self.assertEqual((rest["contracts"], rest["closed"], rest["max_loss"]), (2, False, 400.0))

    def test_bad_input(self):
        with self.assertRaises(JournalError):
            self.add([leg("BUY", "call", 200)], 1.0, n=0)
        with self.assertRaises(JournalError):
            self.j.add_trade(underlying="AA;PL", expiration=EXP, legs=[leg("BUY", "call", 1)], contracts=1,
                             entry=1, rules=self.r, opened_on=None, source="manual")

    def test_import_open_then_close_and_duplicates(self):
        text = ("Buy To Open 2 Contracts AAPL Jan 15 2027 $200 Call Filled at $1.50 12/01/2026\n"
                "Sell To Close 2 Contracts AAPL Jan 15 2027 $200 Call Filled at $2.50 12/05/2026\n")
        preview = self.j.import_orders(parse_orders(text), self.r, commit=False)
        self.assertEqual([x["status"] for x in preview], ["open", "close"])
        self.assertEqual(self.j.all(), [])                         # preview saved nothing
        self.j.import_orders(parse_orders(text), self.r, commit=True)
        trades = self.j.all()
        self.assertEqual(len(trades), 1)
        self.assertEqual((trades[0]["pnl"], trades[0]["closed_on"]), (200.0, "2026-12-05"))
        again = self.j.import_orders(parse_orders(text), self.r, commit=True)
        self.assertEqual([x["status"] for x in again], ["duplicate", "duplicate"])
        self.assertEqual(len(self.j.all()), 1)

    def test_import_close_without_open_is_skipped(self):
        res = self.j.import_orders(parse_orders("Sell To Close 1 AAPL Jan 15 2027 $200 Call Filled at $2"),
                                   self.r, commit=True)
        self.assertEqual(res[0]["status"], "skip")
        self.assertIn("no matching open trade", " ".join(res[0]["warnings"]))

    def test_migrates_old_json_log(self):
        legacy = Path(self.tmp.name) / "positions_live.json"
        legacy.write_text(json.dumps([{"id": "abc", "idea_key": "K", "strategy": "long_call", "underlying": "SPY",
                                       "legs": [leg("BUY", "call", 600) | {"symbol": "S"}], "expiration": "2027-01-15",
                                       "entry": 2.0, "contracts": 1, "max_loss": 200.0, "risk": 200.0,
                                       "opened_at": "2026-12-01T10:00:00-05:00", "closed": False}]))
        j2 = JournalStore(Path(self.tmp.name) / "j2.db", legacy_json=legacy)
        self.assertEqual([t["id"] for t in j2.all()], ["abc"])
        self.assertFalse(legacy.exists())
        j2.close_db()

    def test_csv_export_escapes_formulas(self):
        self.add([leg("BUY", "call", 200)], 1.0, notes="=HYPERLINK(\"x\")")
        out = self.j.export_csv()
        self.assertIn("'=HYPERLINK", out)
        self.assertNotIn(",=HYPERLINK", out)

    def test_leg_signature_ignores_actions(self):
        self.assertEqual(leg_signature([leg("BUY", "put", 63), leg("SELL", "put", 60)]),
                         leg_signature([leg("SELL", "put", 60.0), leg("BUY", "put", 63.0)]))


if __name__ == "__main__":
    unittest.main()
