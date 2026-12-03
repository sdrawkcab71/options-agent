"""Local web server: 127.0.0.1 only, standard library only.

POST protection against other websites (CSRF / DNS rebinding):
- Host header must be 127.0.0.1:<port> or localhost:<port> (all requests)
- Origin header must be present and match this server
- Sec-Fetch-Site, when sent, must be same-origin
- X-CSRF-Token header must equal a random per-process token embedded in the page
- Content-Type must be application/json (forces a CORS preflight cross-site, which we never answer)
"""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import alerts as alerts_mod
from . import exits
from .clock import is_regular_session, now_ny
from .config import DATA_DIR, Rules, RulesError, load_rules, save_settings, settings_schema
from .journal import JournalError, JournalStore
from .order_import import parse_orders
from .positions import check_position
from .scanner import DEMO, LIVE, WATCHLIST, max_age_for, run_scan

HOST = "127.0.0.1"
STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 200_000          # pasted order history can be long


class App:
    def __init__(self, mode: str, provider, vix_source, rules_path=None, port: int = 8765):
        self.mode = mode
        self.provider = provider
        self.vix_source = vix_source
        self.rules_path = rules_path
        self.rules: Rules = load_rules(rules_path)
        self.port = port
        self.csrf = secrets.token_urlsafe(32)
        self.alerts = alerts_mod.AlertBook()
        self.result = None
        self.rules_error: str | None = None
        self._scan_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.last_scan_mono: float | None = None
        self.last_auto_mono: float | None = None
        self.scanning = False
        # Trade journal (SQLite). Demo trades are kept apart from real ones.
        # Watchlist and live share the real journal: it records your actual fills.
        db = "journal_demo.db" if mode == DEMO else "journal.db"
        legacy = DATA_DIR / ("positions_demo.json" if mode == DEMO else "positions_live.json")
        self.journal = JournalStore(DATA_DIR / db, legacy_json=legacy)

    # ---- scanning ---------------------------------------------------------------
    def refresh_wait(self) -> float:
        if self.last_scan_mono is None:
            return 0.0
        return max(0.0, self.rules.refresh_min_seconds - (time.monotonic() - self.last_scan_mono))

    def request_scan(self, reason: str) -> tuple[bool, str]:
        """Start a scan unless one ran less than refresh_min_seconds ago."""
        with self._state_lock:
            wait = self.refresh_wait()
            if self.scanning:
                return False, "A scan is already running."
            if wait > 0:
                return False, f"Refresh is limited to one scan every {self.rules.refresh_min_seconds:g}s. Wait {wait:.0f}s."
            self.scanning = True
            self.last_scan_mono = time.monotonic()
        threading.Thread(target=self._scan, args=(reason,), daemon=True).start()
        return True, "Scan started."

    def _scan(self, reason: str) -> None:
        try:
            with self._scan_lock:
                try:
                    self.rules = load_rules(self.rules_path)
                    self.rules_error = None
                except (RulesError, OSError, ValueError) as e:
                    self.rules_error = f"rules.toml not reloaded, using previous rules: {e}"
                open_risk = self.journal.open_risk()
                held = self.journal.held_keys()
                res = run_scan(self.mode, self.provider, self.vix_source, self.rules, open_risk,
                               held_keys=held)
                if self.rules_error:
                    res.errors.insert(0, self.rules_error)
                res.notes.insert(0, f"Scan trigger: {reason}.")
                ran = res.vix_regime is not None or bool(res.symbols)
                alerts_mod.scan_alerts(self.alerts, res, self.rules.underlying_move_pct,
                                       price_alerts=(self.mode != WATCHLIST))
                if self.mode != WATCHLIST and ran:      # no price alerts on delayed data
                    self._monitor_positions()
                self.result = res
        except Exception as e:  # never crash the server on a bad scan
            traceback.print_exc()
            self.alerts.add("error", "Scan failed", str(e))
        finally:
            with self._state_lock:
                self.scanning = False

    def _monitor_positions(self) -> None:
        max_age = max_age_for(self.mode, self.rules)
        for pos in self.journal.open_positions():
            status, detail, price = check_position(pos, self.provider, self.rules, max_age)
            prev = self.journal.update_status(pos["id"], status, detail, price)
            if status != prev and status in (exits.TARGET, exits.STOP, exits.TIME_EXIT, exits.NOT_MONITORED):
                self.alerts.add("position", f"{status}: {pos['underlying']} {pos['strategy'].replace('_', ' ')}",
                                f"{detail} (entry {pos['entry']:.2f}, {pos['contracts']} contract(s))")

    def scheduler(self, stop: threading.Event) -> None:
        """Startup scan in every mode; live mode also auto-scans during market hours."""
        self.request_scan("startup")
        while not stop.wait(5):
            if self.mode != LIVE:
                continue
            if not is_regular_session(now_ny()):
                continue
            interval = self.rules.auto_scan_minutes * 60
            last = self.last_scan_mono or 0
            if time.monotonic() - last >= interval:
                self.request_scan(f"auto every {self.rules.auto_scan_minutes:g} min")

    # ---- view model -------------------------------------------------------------
    def state(self, after_id: int) -> dict:
        r = self.rules
        res = self.result
        next_auto = None
        if self.mode == LIVE and self.last_scan_mono is not None:
            next_auto = max(0, r.auto_scan_minutes * 60 - (time.monotonic() - self.last_scan_mono))
        return {
            "mode": self.mode,
            "synthetic": bool(getattr(self.provider, "synthetic", False)),
            "provider": self.provider.name,
            "now": now_ny().isoformat(),
            "market_open_now": is_regular_session(now_ny()),
            "scanning": self.scanning,
            "refresh_wait": round(self.refresh_wait(), 1),
            "next_auto_scan_seconds": None if next_auto is None else round(next_auto),
            "result": res.to_json() if res else None,
            "alerts": self.alerts.since(after_id),
            "recent_alerts": self.alerts.recent(),
            "trades": self.journal.all(),
            "journal": self.journal.stats(),
            "monitored": self.mode != WATCHLIST,
            "open_risk": self.journal.open_risk(),
            "rules": {
                "account_size": r.account_size,
                "max_risk_per_trade": r.max_risk_per_trade,
                "max_total_open_risk": r.max_total_open_risk,
                "risk_basis": r.risk_basis,
                "symbols": r.symbols,
                "max_ideas": r.max_ideas,
                "credit_spreads": r.credit_spreads.enabled,
                "target_pct": r.target_pct, "stop_pct": r.stop_pct, "time_exit_dte": r.time_exit_dte,
                "score_weights": r.score_weights,
            },
        }

    def find_idea(self, key: str) -> dict | None:
        if not self.result:
            return None
        for i in self.result.ideas:
            if i.key == key:
                return i.to_json()
        return None


def make_handler(app: App):
    allowed_hosts = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "OptionsScout"
        sys_version = ""

        def log_message(self, fmt, *args):  # quiet; never logs headers
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self'; style-src 'self'; "
                             "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                             "form-action 'none'; base-uri 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj, extra=None):
            self._send(code, json.dumps(obj).encode(), "application/json; charset=utf-8", extra)

        def _host_ok(self) -> bool:
            if self.headers.get("Host", "") not in allowed_hosts:
                self._json(403, {"error": "bad Host header"})
                return False
            return True

        def do_GET(self):
            if not self._host_ok():
                return
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                html = (STATIC / "index.html").read_text(encoding="utf-8")
                html = html.replace("{{CSRF}}", app.csrf).replace("{{MODE}}", app.mode)
                self._send(200, html.encode(), "text/html; charset=utf-8")
            elif url.path in ("/static/app.js", "/static/app.css"):
                f = STATIC / url.path.rsplit("/", 1)[-1]
                ctype = "text/javascript" if f.suffix == ".js" else "text/css"
                self._send(200, f.read_bytes(), ctype + "; charset=utf-8")
            elif url.path == "/api/settings":
                self._json(200, {"fields": settings_schema(app.rules)})
            elif url.path == "/api/trades/export.csv":
                self._send(200, app.journal.export_csv().encode("utf-8-sig"), "text/csv; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="options-scout-trades.csv"'})
            elif url.path == "/api/state":
                try:
                    after = int(parse_qs(url.query).get("after", ["0"])[0])
                except ValueError:
                    after = 0
                self._json(200, app.state(after))
            else:
                self._json(404, {"error": "not found"})

        def _post_ok(self) -> dict | None:
            if not self._host_ok():
                return None
            origin = self.headers.get("Origin")
            if origin not in allowed_origins:
                self._json(403, {"error": "cross-site request refused"})
                return None
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None and site != "same-origin":
                self._json(403, {"error": "cross-site request refused"})
                return None
            token = self.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(token.encode(), app.csrf.encode()):
                self._json(403, {"error": "missing or bad CSRF token"})
                return None
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self._json(415, {"error": "JSON only"})
                return None
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._json(413, {"error": "body too large"})
                return None
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                self._json(400, {"error": "bad JSON"})
                return None
            if not isinstance(body, dict):
                self._json(400, {"error": "bad JSON"})
                return None
            return body

        def do_POST(self):
            body = self._post_ok()
            if body is None:
                return
            path = urlparse(self.path).path
            if path == "/api/refresh":
                ok, msg = app.request_scan("Refresh button")
                self._json(200 if ok else 429, {"ok": ok, "message": msg},
                           None if ok else {"Retry-After": str(int(app.refresh_wait()) + 1)})
            elif path == "/api/positions":
                idea = app.find_idea(str(body.get("idea_key", "")))
                if idea is None:
                    self._json(404, {"error": "That idea is no longer in the current scan."})
                    return
                try:
                    pos = app.journal.add_from_idea(
                        idea, float(body.get("fill_price")), int(body.get("contracts")), app.rules,
                        opened_on=_day(body.get("opened_on")), fees=float(body.get("fees") or 0),
                        notes=str(body.get("notes") or ""))
                except (TypeError, ValueError) as e:
                    self._json(400, {"error": f"bad input: {e}"})
                    return
                self._json(200, {"ok": True, "position": pos})
            elif path.startswith("/api/trades/"):
                self._trades(path.rsplit("/", 1)[-1], body)
            elif path == "/api/settings":
                values = body.get("values")
                if not isinstance(values, dict) or len(values) > 100:
                    self._json(400, {"error": "bad settings payload"})
                    return
                try:
                    with app._scan_lock:          # don't change rules mid-scan
                        app.rules = save_settings(app.rules_path, values)
                        app.rules_error = None
                except RulesError as e:
                    self._json(400, {"error": str(e)})
                    return
                except OSError as e:
                    self._json(500, {"error": f"could not write rules.toml: {e}"})
                    return
                msg = "Saved to rules.toml."
                if body.get("rescan"):
                    ok, scan_msg = app.request_scan("settings saved")
                    msg += " " + scan_msg
                else:
                    msg += " Applies on the next scan."
                self._json(200, {"ok": True, "message": msg, "fields": settings_schema(app.rules)})
            else:
                self._json(404, {"error": "not found"})

        def _trades(self, action: str, body: dict):
            j = app.journal
            try:
                if action == "add":
                    legs = body.get("legs")
                    if not isinstance(legs, list) or not 1 <= len(legs) <= 2:
                        raise ValueError("one or two legs")
                    exp = _day(body.get("expiration"))
                    if exp is None:
                        raise ValueError("expiration date is required")
                    t = j.add_trade(underlying=str(body.get("underlying", "")), expiration=exp,
                                    legs=[{"action": str(l.get("action", "")).upper(), "side": str(l.get("side", "")),
                                           "strike": float(l.get("strike"))} for l in legs],
                                    contracts=int(body.get("contracts")), entry=float(body.get("price")),
                                    rules=app.rules, opened_on=_day(body.get("opened_on")), source="manual",
                                    fees=float(body.get("fees") or 0), notes=str(body.get("notes") or ""))
                    self._json(200, {"ok": True, "trade": t})
                elif action == "close":
                    price = body.get("exit_price")
                    qty = body.get("contracts")
                    t = j.close(str(body.get("id", "")), None if price in (None, "") else float(price),
                                _day(body.get("closed_on")), float(body.get("fees") or 0),
                                None if qty in (None, "") else int(qty))
                    if t is None:
                        self._json(404, {"error": "no such open trade"})
                    else:
                        self._json(200, {"ok": True, "trade": t})
                elif action == "delete":
                    ok = j.delete(str(body.get("id", "")))
                    self._json(200 if ok else 404, {"ok": ok} if ok else {"error": "no such trade"})
                elif action == "notes":
                    ok = j.update_notes(str(body.get("id", "")), str(body.get("notes", "")))
                    self._json(200 if ok else 404, {"ok": ok} if ok else {"error": "no such trade"})
                elif action == "import":
                    orders = parse_orders(str(body.get("text", "")))
                    if not orders:
                        self._json(200, {"ok": True, "results": [], "message":
                                         "No option orders found in that text."})
                        return
                    commit = bool(body.get("commit"))
                    results = j.import_orders(orders, app.rules, commit=commit)
                    n = sum(r["status"] in ("open", "close") for r in results)
                    msg = (f"Saved {n} of {len(results)}." if commit else
                           f"Preview: {n} of {len(results)} will be saved. Nothing saved yet.")
                    self._json(200, {"ok": True, "results": results, "committed": commit, "message": msg})
                else:
                    self._json(404, {"error": "not found"})
            except (JournalError, TypeError, ValueError, KeyError) as e:
                self._json(400, {"error": f"bad input: {e}"})

        def do_OPTIONS(self):
            # No CORS: refuse preflights so other sites can never send JSON POSTs.
            self._json(403, {"error": "CORS not allowed"})

    return Handler


def _day(v) -> date | None:
    """'YYYY-MM-DD' -> date; empty -> None (today is used)."""
    if v in (None, ""):
        return None
    d = date.fromisoformat(str(v)[:10])
    if not (2000 <= d.year <= 2100):
        raise ValueError("date out of range")
    return d


def serve(app: App, open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer((HOST, app.port), make_handler(app))
    httpd.daemon_threads = True
    stop = threading.Event()
    threading.Thread(target=app.scheduler, args=(stop,), daemon=True).start()
    url = f"http://{HOST}:{app.port}/"
    print(f"Options Scout ({app.mode}) running at {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        stop.set()
        httpd.server_close()
