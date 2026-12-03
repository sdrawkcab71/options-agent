"""Security and rate-limit behaviour of the local server (runs the real server on a free port)."""
import http.client
import shutil
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from scout import config
from scout import server as srv
from scout.providers.demo import DemoProvider


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.rules_path = Path(cls.tmp.name) / "rules.toml"
        shutil.copy(Path(__file__).resolve().parent.parent / "rules.toml", cls.rules_path)
        cls.cfg_patch = mock.patch.object(config, "DATA_DIR", Path(cls.tmp.name) / "data")
        cls.cfg_patch.start()
        with mock.patch.object(srv, "DATA_DIR", Path(cls.tmp.name)):
            p = DemoProvider()
            cls.app = srv.App("demo", p, p, cls.rules_path, port=0)
        cls.httpd = ThreadingHTTPServer((srv.HOST, 0), None)
        cls.app.port = cls.httpd.server_address[1]
        cls.httpd.RequestHandlerClass = srv.make_handler(cls.app)
        cls.t = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.cfg_patch.stop()
        cls.tmp.cleanup()

    def req(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.app.port}"}
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.status, r.read(), dict(r.getheaders())
        c.close()
        return out

    def good_headers(self):
        return {"Origin": f"http://127.0.0.1:{self.app.port}", "X-CSRF-Token": self.app.csrf,
                "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}

    def test_binds_loopback_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertEqual(srv.HOST, "127.0.0.1")

    def test_page_has_reminders_and_csp(self):
        status, body, headers = self.req("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("Deloitte independence", text)
        self.assertIn("not financial advice", text)
        self.assertIn(self.app.csrf, text)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_bad_host_rejected(self):  # DNS-rebinding defence
        status, _, _ = self.req("GET", "/api/state", host="evil.example:80")
        self.assertEqual(status, 403)

    def test_post_without_csrf_rejected(self):
        h = self.good_headers()
        del h["X-CSRF-Token"]
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 403)

    def test_post_wrong_csrf_rejected(self):
        h = self.good_headers()
        h["X-CSRF-Token"] = "nope"
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 403)

    def test_post_cross_origin_rejected(self):
        h = self.good_headers()
        h["Origin"] = "https://evil.example"
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 403)
        h = self.good_headers()
        del h["Origin"]
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 403)
        h = self.good_headers()
        h["Sec-Fetch-Site"] = "cross-site"
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 403)

    def test_post_form_content_type_rejected(self):
        h = self.good_headers()
        h["Content-Type"] = "application/x-www-form-urlencoded"
        self.assertEqual(self.req("POST", "/api/refresh", {}, h)[0], 415)

    def test_preflight_refused(self):
        self.assertEqual(self.req("OPTIONS", "/api/refresh")[0], 403)

    def test_settings_get_and_post(self):
        status, body, _ = self.req("GET", "/api/settings")
        self.assertEqual(status, 200)
        fields = json.loads(body)["fields"]
        self.assertTrue(any(f["key"] == "account_size" for f in fields))
        h = self.good_headers()
        no_csrf = dict(h)
        del no_csrf["X-CSRF-Token"]
        self.assertEqual(self.req("POST", "/api/settings", {"values": {"universe.max_ideas": "2"}}, no_csrf)[0], 403)
        s, b, _ = self.req("POST", "/api/settings", {"values": {"universe.max_ideas": "11"}}, h)
        self.assertEqual(s, 400)
        self.assertIn("hard rule", json.loads(b)["error"])
        s, b, _ = self.req("POST", "/api/settings", {"values": {"universe.max_ideas": "2"}}, h)
        self.assertEqual(s, 200, b)
        self.assertEqual(self.app.rules.max_ideas, 2)
        self.assertIn("max_ideas = 2", self.rules_path.read_text())

    def test_refresh_rate_limit_and_logging(self):
        h = self.good_headers()
        s1, b1, _ = self.req("POST", "/api/refresh", {}, h)
        self.assertEqual(s1, 200, b1)
        s2, b2, hdr = self.req("POST", "/api/refresh", {}, h)
        self.assertEqual(s2, 429)
        self.assertIn("Retry-After", hdr)
        # wait for the scan, then log a position from an idea if there is one
        for _ in range(50):
            if self.app.result is not None and not self.app.scanning:
                break
            time.sleep(0.1)
        state = json.loads(self.req("GET", "/api/state")[1])
        self.assertTrue(state["synthetic"])
        ideas = state["result"]["ideas"]
        if ideas:
            idea = ideas[0]
            s, b, _ = self.req("POST", "/api/positions",
                               {"idea_key": idea["key"], "fill_price": idea["limit_price"], "contracts": 1}, h)
            self.assertEqual(s, 200, b)
            pos = json.loads(b)["position"]
            s, b, _ = self.req("POST", "/api/trades/close", {"id": pos["id"], "exit_price": 0}, h)
            self.assertEqual(s, 200, b)
            self.assertTrue(json.loads(b)["trade"]["closed"])
        s, _, _ = self.req("POST", "/api/positions", {"idea_key": "nope", "fill_price": 1, "contracts": 1}, h)
        self.assertEqual(s, 404)

    def test_trade_journal_routes(self):
        h = self.good_headers()
        trade = {"underlying": "aapl", "expiration": "2027-01-15", "contracts": 2, "price": 1.25,
                 "legs": [{"action": "BUY", "side": "call", "strike": 200}], "notes": "=cmd|' /C calc'!A0"}
        # CSRF still required on the new routes
        bad = dict(h)
        bad.pop("X-CSRF-Token")
        self.assertEqual(self.req("POST", "/api/trades/add", trade, bad)[0], 403)
        s, b, _ = self.req("POST", "/api/trades/add", trade, h)
        self.assertEqual(s, 200, b)
        t = json.loads(b)["trade"]
        self.assertEqual((t["underlying"], t["strategy"], t["max_loss"]), ("AAPL", "long_call", 250.0))
        # paste: preview saves nothing, save closes the trade
        text = "Sell To Close 2 Contracts AAPL Jan 15 2027 $200 Call Filled at $2.00"
        s, b, _ = self.req("POST", "/api/trades/import", {"text": text, "commit": False}, h)
        self.assertEqual(json.loads(b)["results"][0]["status"], "close")
        self.assertFalse(self.app.journal.get(t["id"])["closed"])
        s, b, _ = self.req("POST", "/api/trades/import", {"text": text, "commit": True}, h)
        self.assertEqual(s, 200, b)
        self.assertEqual(self.app.journal.get(t["id"])["pnl"], 150.0)
        # export: CSV download, formula-looking notes neutralised
        s, b, hdr = self.req("GET", "/api/trades/export.csv")
        self.assertEqual(s, 200)
        self.assertIn("text/csv", hdr["Content-Type"])
        self.assertIn("'=cmd", b.decode("utf-8-sig"))
        s, b, _ = self.req("POST", "/api/trades/delete", {"id": t["id"]}, h)
        self.assertEqual(s, 200, b)
        self.assertIsNone(self.app.journal.get(t["id"]))
        s, b, _ = self.req("POST", "/api/trades/add", dict(trade, legs=[]), h)
        self.assertEqual(s, 400)


if __name__ == "__main__":
    unittest.main()
