"""Trade journal: the trades you tell the app about, stored locally in SQLite
(scout_data/journal.db; Python's built-in sqlite3, no server, no extra install).

Trades get here three ways: "I bought this" on an idea, the "Add a trade" form, or
pasting order text / a Fidelity CSV into "Import orders". Nothing here talks to a broker.

Prices are per share, like an option quote: `entry` is the debit you paid (long option,
debit spread) or the credit you received (credit spread, short option). P&L is in dollars
for the whole position after fees.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import threading
import uuid
from datetime import date
from pathlib import Path

from .clock import now_ny, today_ny
from .config import Rules

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id            TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL,          -- idea | manual | import | migrated
    opened_on     TEXT NOT NULL,          -- YYYY-MM-DD
    underlying    TEXT NOT NULL,
    strategy      TEXT NOT NULL,          -- long_call, put_debit_spread, ...
    expiration    TEXT NOT NULL,          -- YYYY-MM-DD
    contracts     INTEGER NOT NULL,
    entry         REAL NOT NULL,          -- per share: debit paid or credit received
    legs          TEXT NOT NULL,          -- JSON [{action, side, strike, symbol}]
    max_loss      REAL,                   -- dollars; NULL = undefined (short call)
    risk          REAL NOT NULL,          -- counts toward the total open risk cap
    fees          REAL NOT NULL DEFAULT 0,
    idea_key      TEXT,
    score         REAL,
    notes         TEXT NOT NULL DEFAULT '',
    closed        INTEGER NOT NULL DEFAULT 0,
    closed_on     TEXT,
    exit_price    REAL,
    pnl           REAL,                   -- realized, after fees
    status        TEXT,
    status_detail TEXT,
    last_price    REAL,
    last_check    TEXT
);
CREATE INDEX IF NOT EXISTS trades_open ON trades (closed, underlying);
"""

_COLS = ("id created_at source opened_on underlying strategy expiration contracts entry legs "
         "max_loss risk fees idea_key score notes closed closed_on exit_price pnl status "
         "status_detail last_price last_check").split()


class JournalError(ValueError):
    pass


# ---- pure helpers -------------------------------------------------------------------
def occ_symbol(underlying: str, expiration: date, side: str, strike: float) -> str:
    return (f"{underlying}{expiration:%y%m%d}{'C' if side == 'call' else 'P'}"
            f"{int(round(strike * 1000)):08d}")


def is_credit(strategy: str) -> bool:
    return strategy.endswith("credit_spread") or strategy.startswith("short_")


def classify(legs: list[dict]) -> str:
    """Strategy name for 1 option or a 2-leg vertical (same side, one bought, one sold)."""
    if len(legs) == 1:
        leg = legs[0]
        return f"{'long' if leg['action'] == 'BUY' else 'short'}_{leg['side']}"
    if len(legs) == 2:
        a, b = legs
        if a["side"] == b["side"] and {a["action"], b["action"]} == {"BUY", "SELL"} \
                and a["strike"] != b["strike"]:
            buy = a if a["action"] == "BUY" else b
            sell = b if buy is a else a
            debit = buy["strike"] < sell["strike"] if a["side"] == "call" else buy["strike"] > sell["strike"]
            return f"{a['side']}_{'debit' if debit else 'credit'}_spread"
    raise JournalError("only single options and 2-leg vertical spreads (same expiration, "
                       "one bought and one sold, both calls or both puts) are supported")


def leg_signature(legs: list[dict]) -> tuple:
    """What identifies a position for matching a closing order: sides and strikes only."""
    return tuple(sorted((leg["side"], round(float(leg["strike"]), 3)) for leg in legs))


def risk_numbers(strategy: str, legs: list[dict], entry: float, contracts: int,
                 rules: Rules) -> tuple[float | None, float]:
    """(max_loss, risk) in dollars."""
    if strategy.endswith("credit_spread"):
        width = abs(legs[0]["strike"] - legs[1]["strike"])
        max_loss = round(max(width - entry, 0) * 100 * contracts, 2)
        return max_loss, max_loss
    if strategy == "short_put":
        max_loss = round(max(legs[0]["strike"] - entry, 0) * 100 * contracts, 2)
        return max_loss, max_loss
    if strategy == "short_call":
        return None, 0.0          # undefined risk: shown as such, not counted
    max_loss = round(entry * 100 * contracts, 2)
    risk = max_loss if rules.risk_basis == "premium" else round(max_loss * rules.stop_pct / 100, 2)
    return max_loss, risk


def pnl_dollars(strategy: str, entry: float, exit_price: float, contracts: int, fees: float) -> float:
    per = (entry - exit_price) if is_credit(strategy) else (exit_price - entry)
    return round(per * 100 * contracts - fees, 2)


def _csv_safe(v) -> str:
    """Stop spreadsheet formula injection when the export is opened in Excel."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") and not _is_number(s) else s


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


# ---- the store ----------------------------------------------------------------------
class JournalStore:
    def __init__(self, path: Path, legacy_json: Path | None = None):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        if legacy_json is not None and legacy_json.exists():
            self._migrate(legacy_json)

    def close_db(self) -> None:
        with self._lock:
            self._db.close()

    # ---- reading ----
    def _row(self, r: sqlite3.Row) -> dict:
        d = {k: r[k] for k in _COLS}
        d["legs"] = json.loads(d["legs"])
        d["closed"] = bool(d["closed"])
        d["opened_at"] = d["opened_on"]           # name used by the monitor / older UI
        d["unrealized"] = (pnl_dollars(d["strategy"], d["entry"], d["last_price"], d["contracts"], 0)
                           if not d["closed"] and d["last_price"] is not None else None)
        return d

    def all(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM trades ORDER BY closed, opened_on DESC, created_at DESC").fetchall()
        return [self._row(r) for r in rows]

    def get(self, trade_id: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return self._row(r) if r else None

    def open_positions(self) -> list[dict]:
        return [t for t in self.all() if not t["closed"]]

    def open_risk(self) -> float:
        with self._lock:
            v = self._db.execute("SELECT COALESCE(SUM(risk), 0) FROM trades WHERE closed = 0").fetchone()[0]
        return round(float(v), 2)

    def held_keys(self) -> set[str]:
        """Idea keys and option symbols of open trades (the scanner skips these)."""
        out: set[str] = set()
        for t in self.open_positions():
            if t["idea_key"]:
                out.add(t["idea_key"])
            out.update(leg["symbol"] for leg in t["legs"] if leg.get("symbol"))
        return out

    def stats(self) -> dict:
        trades = self.all()
        open_ = [t for t in trades if not t["closed"]]
        closed = [t for t in trades if t["closed"] and t["pnl"] is not None]
        wins = [t for t in closed if t["pnl"] > 0]
        losses = [t for t in closed if t["pnl"] <= 0]
        unreal = [t["unrealized"] for t in open_ if t["unrealized"] is not None]
        return {
            "open_count": len(open_),
            "open_risk": round(sum(t["risk"] for t in open_), 2),
            "open_cost": round(sum((t["max_loss"] or 0) if not is_credit(t["strategy"]) else 0
                                   for t in open_), 2),
            "unrealized": round(sum(unreal), 2) if unreal else None,
            "unrealized_count": len(unreal),
            "closed_count": len(closed),
            "realized": round(sum(t["pnl"] for t in closed), 2),
            "wins": len(wins), "losses": len(losses),
            "win_rate": round(len(wins) / len(closed), 3) if closed else None,
            "avg_win": round(sum(t["pnl"] for t in wins) / len(wins), 2) if wins else None,
            "avg_loss": round(sum(t["pnl"] for t in losses) / len(losses), 2) if losses else None,
        }

    # ---- writing ----
    def _insert(self, t: dict) -> dict:
        t = dict(t)
        t["legs"] = json.dumps(t["legs"])
        t["closed"] = int(bool(t.get("closed")))
        cols = [c for c in _COLS if c in t]
        self._db.execute(f"INSERT INTO trades ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [t[c] for c in cols])
        return self._row(self._db.execute("SELECT * FROM trades WHERE id = ?", (t["id"],)).fetchone())

    def _new_trade(self, *, underlying: str, expiration: date, legs: list[dict], contracts: int,
                   entry: float, rules: Rules, opened_on: date | None, source: str, fees: float = 0.0,
                   notes: str = "", idea_key: str | None = None, score: float | None = None,
                   strategy: str | None = None) -> dict:
        underlying = str(underlying).strip().upper()
        if not underlying or not underlying.replace(".", "").isalpha() or len(underlying) > 10:
            raise JournalError("bad symbol")
        if contracts < 1 or contracts > 10_000:
            raise JournalError("contracts must be 1 or more")
        if not (0 <= entry < 100_000):
            raise JournalError("price must be 0 or more")
        if fees < 0:
            raise JournalError("fees must be 0 or more")
        clean = []
        for leg in legs:
            side = str(leg["side"]).lower()
            action = str(leg["action"]).upper()
            strike = float(leg["strike"])
            if side not in ("call", "put") or action not in ("BUY", "SELL") or strike <= 0:
                raise JournalError("each leg needs Buy/Sell, Call/Put and a strike above 0")
            clean.append({"action": action, "side": side, "strike": strike,
                          "symbol": leg.get("symbol") or occ_symbol(underlying, expiration, side, strike)})
        strategy = strategy or classify(clean)
        max_loss, risk = risk_numbers(strategy, clean, entry, contracts, rules)
        return {
            "id": uuid.uuid4().hex[:10], "created_at": now_ny().isoformat(), "source": source,
            "opened_on": (opened_on or today_ny()).isoformat(), "underlying": underlying,
            "strategy": strategy, "expiration": expiration.isoformat(), "contracts": int(contracts),
            "entry": round(float(entry), 4), "legs": clean, "max_loss": max_loss, "risk": risk,
            "fees": round(float(fees), 2), "idea_key": idea_key, "score": score,
            "notes": str(notes)[:500], "closed": False, "status": "NEW",
            "status_detail": "not checked yet",
        }

    def add_trade(self, **kw) -> dict:
        with self._lock:
            return self._insert(self._new_trade(**kw))

    def add_from_idea(self, idea: dict, fill_price: float, contracts: int, rules: Rules,
                      opened_on: date | None = None, fees: float = 0.0, notes: str = "") -> dict:
        if fill_price <= 0 or contracts <= 0:
            raise ValueError("fill price and contracts must be positive")
        return self.add_trade(
            underlying=idea["underlying"], expiration=date.fromisoformat(idea["expiration"]),
            legs=idea["legs"], contracts=contracts, entry=fill_price, rules=rules,
            opened_on=opened_on, source="idea", fees=fees, notes=notes, idea_key=idea["key"],
            score=idea.get("score"), strategy=idea["strategy"])

    def close(self, trade_id: str, exit_price: float | None = None, closed_on: date | None = None,
              fees: float = 0.0, contracts: int | None = None) -> dict | None:
        """Close all (or `contracts` of) an open trade. A partial close splits the trade."""
        with self._lock:
            return self._close_nolock(trade_id, exit_price, closed_on, fees, contracts)

    def _close_nolock(self, trade_id, exit_price, closed_on, fees, contracts):
        r = self._db.execute("SELECT * FROM trades WHERE id = ? AND closed = 0", (trade_id,)).fetchone()
        if r is None:
            return None
        t = self._row(r)
        if exit_price is not None and exit_price < 0:
            raise JournalError("exit price must be 0 or more")
        qty = t["contracts"] if contracts is None else int(contracts)
        if qty < 1:
            raise JournalError("contracts to close must be 1 or more")
        closed_on_s = (closed_on or today_ny()).isoformat()
        if qty < t["contracts"]:
            # split: the closed part becomes its own row; the rest stays open
            share = qty / t["contracts"]
            part = dict(t, id=uuid.uuid4().hex[:10], contracts=qty,
                        max_loss=None if t["max_loss"] is None else round(t["max_loss"] * share, 2),
                        risk=round(t["risk"] * share, 2), fees=round(t["fees"] * share, 2))
            for k in ("opened_at", "unrealized"):
                part.pop(k, None)
            self._db.execute("UPDATE trades SET contracts = ?, max_loss = ?, risk = ?, fees = ? WHERE id = ?",
                             (t["contracts"] - qty,
                              None if t["max_loss"] is None else round(t["max_loss"] - part["max_loss"], 2),
                              round(t["risk"] - part["risk"], 2), round(t["fees"] - part["fees"], 2), t["id"]))
            self._insert(part)
            t = part
        total_fees = round(t["fees"] + fees, 2)
        pnl = None if exit_price is None else pnl_dollars(t["strategy"], t["entry"], exit_price, qty, total_fees)
        self._db.execute("UPDATE trades SET closed = 1, closed_on = ?, exit_price = ?, pnl = ?, fees = ?, "
                         "status = 'CLOSED', status_detail = '' WHERE id = ?",
                         (closed_on_s, exit_price, pnl, total_fees, t["id"]))
        return self._row(self._db.execute("SELECT * FROM trades WHERE id = ?", (t["id"],)).fetchone())

    def delete(self, trade_id: str) -> bool:
        with self._lock:
            return self._db.execute("DELETE FROM trades WHERE id = ?", (trade_id,)).rowcount > 0

    def update_notes(self, trade_id: str, notes: str) -> bool:
        with self._lock:
            return self._db.execute("UPDATE trades SET notes = ? WHERE id = ?",
                                    (str(notes)[:500], trade_id)).rowcount > 0

    def update_status(self, trade_id: str, status: str, detail: str, price: float | None) -> str | None:
        """Store the monitor's status; return the previous one."""
        with self._lock:
            r = self._db.execute("SELECT status FROM trades WHERE id = ?", (trade_id,)).fetchone()
            if r is None:
                return None
            self._db.execute("UPDATE trades SET status = ?, status_detail = ?, last_price = ?, last_check = ? "
                             "WHERE id = ?", (status, detail, price, now_ny().isoformat(), trade_id))
            return r["status"]

    # ---- import (pasted orders) ----
    def import_orders(self, orders: list, rules: Rules, commit: bool) -> list[dict]:
        """Apply parsed orders in one transaction. commit=False is a preview: everything is
        computed exactly as it would be saved, then rolled back."""
        results = []
        with self._lock:
            self._db.execute("BEGIN")
            try:
                for o in orders:
                    results.append(self._apply_order(o, rules))
            except Exception:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT" if commit else "ROLLBACK")
        return results

    def _open_matches(self, underlying: str, expiration: str, sig: tuple) -> list[dict]:
        rows = self._db.execute("SELECT * FROM trades WHERE closed = 0 AND underlying = ? AND expiration = ? "
                                "ORDER BY opened_on, created_at", (underlying, expiration)).fetchall()
        return [t for t in map(self._row, rows) if leg_signature(t["legs"]) == sig]

    def _apply_order(self, o, rules: Rules) -> dict:
        desc = o.describe()
        out = {"raw": o.raw[:160], "summary": desc, "warnings": list(o.warnings), "status": "skip"}
        if o.error:
            out["warnings"].append(o.error)
            return out
        exp = o.expiration.isoformat()
        sig = leg_signature(o.legs)
        matches = self._open_matches(o.underlying, exp, sig)
        effect = o.effect
        if effect is None:
            effect = "close" if matches else "open"
            out["warnings"].append(f"open/close not stated; treated as {effect.upper()}")
        if effect == "open":
            if o.price is None:
                out["warnings"].append("no price found: add this one with the form instead")
                return out
            try:
                trade = self._new_trade(underlying=o.underlying, expiration=o.expiration, legs=o.legs,
                                        contracts=o.qty, entry=o.price, rules=rules, opened_on=o.traded_on,
                                        source="import", fees=o.fees)
            except JournalError as e:
                out["warnings"].append(str(e))
                return out
            dup = self._db.execute(
                "SELECT id FROM trades WHERE underlying = ? AND expiration = ? AND opened_on = ? AND contracts = ? "
                "AND ABS(entry - ?) < 0.00001 AND strategy = ?",
                (trade["underlying"], exp, trade["opened_on"], trade["contracts"], trade["entry"],
                 trade["strategy"])).fetchall()
            if any(leg_signature(self.get_nolock(r["id"])["legs"]) == sig for r in dup):
                out["status"] = "duplicate"
                out["warnings"].append("already in the journal; skipped")
                return out
            self._insert(trade)
            out["status"] = "open"
            out["summary"] = f"OPEN {desc}"
            return out
        # close
        price = o.price
        if price is None:
            out["warnings"].append("no exit price found: close it from My trades instead")
            return out
        if not matches:
            prior = self._db.execute(
                "SELECT * FROM trades WHERE closed = 1 AND underlying = ? AND expiration = ? AND closed_on = ? "
                "AND ABS(exit_price - ?) < 0.00001", (o.underlying, exp,
                                                       (o.traded_on or today_ny()).isoformat(), price)).fetchall()
            if any(leg_signature(self._row(r)["legs"]) == sig for r in prior):
                out["status"] = "duplicate"
                out["warnings"].append("this close is already recorded; skipped")
            else:
                out["warnings"].append("no matching open trade in the journal; import the opening order first")
            return out
        left = o.qty
        closed_ids, pnl = [], 0.0
        fee_left = o.fees
        for t in matches:
            if left <= 0:
                break
            n = min(left, t["contracts"])
            c = self._close_nolock(t["id"], price, o.traded_on, fee_left, n)
            fee_left = 0.0
            left -= n
            closed_ids.append(c["id"])
            pnl += c["pnl"] or 0
        if left > 0:
            out["warnings"].append(f"{left} more contract(s) closed than the journal had open")
        out["status"] = "close"
        out["summary"] = f"CLOSE {desc}: realized {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}"
        return out

    def get_nolock(self, trade_id: str) -> dict:
        return self._row(self._db.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone())

    # ---- export ----
    def export_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["opened_on", "underlying", "strategy", "expiration", "legs", "contracts", "entry",
                    "fees", "max_loss", "status", "closed_on", "exit_price", "realized_pnl", "notes",
                    "source", "id"])
        for t in self.all():
            legs = " / ".join(f"{leg['action']} {leg['strike']:g} {leg['side']}" for leg in t["legs"])
            w.writerow([_csv_safe(v) for v in (
                t["opened_on"], t["underlying"], t["strategy"], t["expiration"], legs, t["contracts"],
                t["entry"], t["fees"], t["max_loss"], "closed" if t["closed"] else "open", t["closed_on"],
                t["exit_price"], t["pnl"], t["notes"], t["source"], t["id"])])
        return buf.getvalue()

    # ---- one-time move from the old JSON log ----
    def _migrate(self, legacy: Path) -> None:
        try:
            items = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        with self._lock:
            have = {r[0] for r in self._db.execute("SELECT id FROM trades")}
            for p in items if isinstance(items, list) else []:
                try:
                    if p["id"] in have:
                        continue
                    self._insert({
                        "id": p["id"], "created_at": p.get("opened_at") or now_ny().isoformat(),
                        "source": "migrated", "opened_on": str(p.get("opened_at", ""))[:10] or today_ny().isoformat(),
                        "underlying": p["underlying"], "strategy": p["strategy"], "expiration": p["expiration"],
                        "contracts": int(p["contracts"]), "entry": float(p["entry"]), "legs": p["legs"],
                        "max_loss": p.get("max_loss"), "risk": float(p.get("risk", p.get("max_loss", 0)) or 0),
                        "fees": 0.0, "idea_key": p.get("idea_key"), "notes": "",
                        "closed": bool(p.get("closed")),
                        "closed_on": str(p.get("closed_at"))[:10] if p.get("closed_at") else None,
                        "status": p.get("status"), "status_detail": p.get("status_detail"),
                        "last_price": p.get("last_price"), "last_check": p.get("last_check"),
                    })
                except (KeyError, TypeError, ValueError):
                    continue
        try:
            legacy.replace(legacy.with_suffix(".migrated.json"))
        except OSError:
            pass
