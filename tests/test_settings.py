import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from scout import config
from scout.config import RulesError, load_rules, rules_from_dict, save_settings, settings_schema, update_toml_text

REAL = Path(__file__).resolve().parent.parent / "rules.toml"


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "rules.toml"
        shutil.copy(REAL, self.path)
        self.patch = mock.patch.object(config, "DATA_DIR", Path(self.tmp.name) / "data")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_update_keeps_comments_and_other_lines(self):
        text = self.path.read_text()
        new = update_toml_text(text, {("universe", "max_ideas"): 4})
        self.assertIn("max_ideas = 4", new)
        self.assertIn("# never padded", new)
        self.assertEqual(len(text.splitlines()), len(new.splitlines()))
        tomllib.loads(new)

    def test_save_valid_values(self):
        r = save_settings(self.path, {"universe.max_ideas": "4", "account.account_size": "10000",
                                      "universe.symbols": "spy, iwm", "credit_spreads.enabled": True,
                                      "data.chain_dte_targets": "20, 35"})
        self.assertEqual(r.max_ideas, 4)
        self.assertEqual(r.account_size, 10000)
        self.assertEqual(r.symbols, ["SPY", "IWM"])
        self.assertTrue(r.credit_spreads.enabled)
        reloaded = load_rules(self.path)
        self.assertEqual(reloaded.chain_dte_targets, [20, 35])
        self.assertTrue((config.DATA_DIR / "rules.backup.toml").exists())

    def test_hard_rules_cannot_be_broken(self):
        before = self.path.read_text()
        bad_inputs = [
            {"universe.max_ideas": "11"},
            {"modes.refresh_min_seconds": "10"},
            {"modes.watchlist_max_age_days": "7"},
            {"long_options.min_dte": "0"},
            {"universe.symbols": 'SPY"]\n[evil'},
            {"account.risk_basis": "yolo"},
            {"universe.max_ideas": "2.5"},
            {"nope.key": "1"},
            {"long_options.min_delta": "0.7"},
        ]
        for form in bad_inputs:
            with self.subTest(form=form):
                with self.assertRaises(RulesError):
                    save_settings(self.path, form)
        self.assertEqual(self.path.read_text(), before)   # nothing written

    def test_no_changes_no_write(self):
        before = self.path.stat().st_mtime_ns
        save_settings(self.path, {"universe.max_per_symbol": str(load_rules(self.path).max_per_symbol)})
        self.assertEqual(self.path.stat().st_mtime_ns, before)


    def test_score_weights_validated(self):
        raw = {"scoring": {"trend": 0, "vol_edge": 0, "payoff": 0, "liquidity": 0, "days_to_expiry": 0,
                           "delta": 0, "market_alignment": 0}}
        with self.assertRaises(RulesError):
            rules_from_dict(raw)
        raw["scoring"]["trend"] = -5
        with self.assertRaises(RulesError):
            rules_from_dict(raw)
        raw["scoring"]["trend"] = 30
        self.assertEqual(rules_from_dict(raw).score_weights["trend"], 30)

    def test_weights_on_settings_page(self):
        keys = {(f["section"], f["key"]) for f in settings_schema(rules_from_dict({}))}
        self.assertIn(("scoring", "market_alignment"), keys)
        self.assertIn(("news", "enabled"), keys)


if __name__ == "__main__":
    unittest.main()
