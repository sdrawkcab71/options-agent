import io
import json
import os
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from scout.providers import cboe_vix
from scout.providers.base import DataError
from scout.providers.marketdata import MarketDataProvider, parse_chain, token_from_env

FIX = Path(__file__).parent / "fixtures"


class FakeResp:
    def __init__(self, status, body, headers=None):
        self.status = status
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_returning(status, body, headers=None, seen=None):
    def _open(req, timeout=None):
        if seen is not None:
            seen.append(req)
        if status >= 400:
            hdrs = Message()
            for k, v in (headers or {}).items():
                hdrs[k] = v
            raise urllib.error.HTTPError(req.full_url, status, "err", hdrs,
                                         io.BytesIO(json.dumps(body).encode()))
        return FakeResp(status, body, headers)
    return _open


class MarketDataTests(unittest.TestCase):
    def test_parse_real_chain_fixture(self):
        rows = parse_chain(json.loads((FIX / "marketdata_chain_spy.json").read_text()))
        self.assertEqual(len(rows), 3)
        r = rows[0]
        self.assertEqual(r.side, "call")
        self.assertEqual(r.underlying, "SPY")
        self.assertEqual(str(r.expiration), "2026-12-18")
        self.assertIsNotNone(r.delta)
        self.assertIsNotNone(r.iv)
        self.assertIsNotNone(r.updated)

    def test_203_is_success_and_credits_counted(self):
        body = json.loads((FIX / "marketdata_chain_spy.json").read_text())
        seen = []
        p = MarketDataProvider("tok123", opener=opener_returning(
            203, body, {"X-Api-Ratelimit-Consumed": "3", "X-Api-Ratelimit-Remaining": "9000",
                        "X-Api-Ratelimit-Limit": "10000"}, seen))
        rows = p.chain("SPY", "call", [21, 30], (0.3, 0.65))
        self.assertEqual(len(rows), 3)
        self.assertEqual(p.stats.credits, 3)
        self.assertEqual(p.stats.credits_remaining, 9000)
        req = seen[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer tok123")
        self.assertNotIn("tok123", req.full_url)          # token never in the URL
        self.assertIn("dte=21%2C30", req.full_url)
        self.assertIn("side=call", req.full_url)

    def test_no_data_returns_empty(self):
        p = MarketDataProvider("t", opener=opener_returning(200, {"s": "no_data"}))
        self.assertEqual(p.chain("SPY", "put", [30], (0.3, 0.6)), [])

    def test_auth_and_plan_errors(self):
        for code, text in ((401, "Unauthorized"), (402, "Payment"), (429, "credit limit")):
            p = MarketDataProvider("t", opener=opener_returning(code, {"s": "error", "errmsg": "x"}))
            with self.assertRaises(DataError) as cm:
                p.price("SPY")
            self.assertIn(text, str(cm.exception))

    def test_token_only_from_env_and_hidden(self):
        with mock.patch.dict(os.environ, {"MARKETDATA_TOKEN": "  secret-abc  "}):
            self.assertEqual(token_from_env(), "secret-abc")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(token_from_env())
            with self.assertRaises(DataError):
                MarketDataProvider(token_from_env())
        self.assertNotIn("secret", repr(MarketDataProvider("secret-abc")))


class CboeTests(unittest.TestCase):
    def test_history_csv(self):
        raw = b"DATE,OPEN,HIGH,LOW,CLOSE\n12/01/2026,21.37,21.41,19.10,19.26\n12/02/2026,19.86,19.93,18.19,18.38\n"
        v = cboe_vix.parse_history(raw)
        self.assertEqual(v.value, 18.38)
        self.assertEqual(v.as_of.date().isoformat(), "2026-12-02")

    def test_intraday_json_assumed_shape(self):
        raw = json.dumps({"timestamp": "2026-12-03 11:05:00",
                          "data": {"symbol": "^VIX", "current_price": 17.9,
                                   "last_trade_time": "2026-12-03T11:04:58"}}).encode()
        v = cboe_vix.parse_intraday(raw)
        self.assertEqual(v.value, 17.9)
        self.assertEqual(v.as_of.hour, 11)

    def test_bad_formats_raise(self):
        with self.assertRaises(DataError):
            cboe_vix.parse_intraday(b"<html>blocked</html>")
        with self.assertRaises(DataError):
            cboe_vix.parse_history(b"nope")


if __name__ == "__main__":
    unittest.main()


class NewsParseTests(unittest.TestCase):
    def test_parse_news_keeps_only_http_links_and_recent_items(self):
        from datetime import date
        from scout.providers.marketdata import parse_news
        d = {"s": "ok", "headline": ["Good", "Bad link", "Old"],
             "source": ["https://www.example.com/a", "javascript:alert(1)", "https://example.com/old"],
             "publicationDate": ["1796300000", "1796300000", "1600000000"]}
        out = parse_news(d, since=date(2026, 11, 1))
        self.assertEqual([n["headline"] for n in out], ["Good", "Bad link"])
        self.assertEqual(out[0]["source"], "example.com")
        self.assertEqual(out[1]["url"], "")
