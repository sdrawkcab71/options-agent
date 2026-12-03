"""Trades the user says they entered ("I entered this"), stored as local JSON.
This is a log only: nothing here talks to a broker."""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

from . import exits
from .clock import age_minutes, now_ny, today_ny
from .config import Rules


class PositionStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._items: list[dict] = []
        if path.exists():
            try:
                self._items = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                backup = path.with_suffix(".corrupt.json")
                path.replace(backup)
                self._items = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._items]

    def open_positions(self) -> list[dict]:
        return [p for p in self.all() if not p.get("closed")]

    def open_risk(self) -> float:
        return sum(float(p.get("risk", p.get("max_loss", 0))) for p in self.open_positions())

    def add_from_idea(self, idea: dict, fill_price: float, contracts: int, rules: Rules) -> dict:
        if fill_price <= 0 or contracts <= 0:
            raise ValueError("fill price and contracts must be positive")
        is_credit = idea["strategy"].endswith("credit_spread")
        if is_credit:
            width = abs(idea["legs"][0]["strike"] - idea["legs"][1]["strike"])
            max_loss = round((width - fill_price) * 100 * contracts, 2)
            risk = max_loss
        else:
            max_loss = round(fill_price * 100 * contracts, 2)
            risk = max_loss if rules.risk_basis == "premium" else round(max_loss * rules.stop_pct / 100, 2)
        pos = {
            "id": uuid.uuid4().hex[:10],
            "idea_key": idea["key"],
            "strategy": idea["strategy"],
            "underlying": idea["underlying"],
            "legs": idea["legs"],
            "expiration": idea["expiration"],
            "entry": round(fill_price, 2),
            "contracts": int(contracts),
            "max_loss": max_loss,
            "risk": risk,
            "opened_at": now_ny().isoformat(),
            "closed": False,
            "status": "NEW",
            "status_detail": "not checked yet",
            "last_price": None,
            "last_check": None,
        }
        with self._lock:
            self._items.append(pos)
            self._save()
        return pos

    def close(self, pos_id: str) -> bool:
        with self._lock:
            for p in self._items:
                if p["id"] == pos_id and not p.get("closed"):
                    p["closed"] = True
                    p["closed_at"] = now_ny().isoformat()
                    self._save()
                    return True
        return False

    def update_status(self, pos_id: str, status: str, detail: str, price: float | None) -> str | None:
        """Store the new status; return the previous one."""
        with self._lock:
            for p in self._items:
                if p["id"] == pos_id:
                    prev = p.get("status")
                    p.update(status=status, status_detail=detail, last_price=price,
                             last_check=now_ny().isoformat())
                    self._save()
                    return prev
        return None


def check_position(pos: dict, provider, rules: Rules, max_age_minutes: float,
                   today: date | None = None, now: datetime | None = None) -> tuple[str, str, float | None]:
    """Quote every leg and run the exit rules. No fresh quote -> NOT MONITORED."""
    today = today or today_ny()
    now = now or now_ny()
    exp = date.fromisoformat(pos["expiration"])
    value = 0.0
    fresh = True
    for leg in pos["legs"]:
        try:
            q = provider.option_quote(leg["symbol"])
        except Exception:
            q = None
        mid = q.fair_mid() if q else None
        age = age_minutes(q.updated, now) if q else None
        if mid is None or age is None or age > max_age_minutes:
            fresh = False
            break
        # long option: value = mid; credit spread: cost to close = short mid - long mid
        value += mid if (leg["action"] == "BUY") != pos["strategy"].endswith("credit_spread") else -mid
    current = round(value, 2) if fresh else None
    status, detail = exits.evaluate(pos["strategy"], pos["entry"], exp, current, today, rules, fresh)
    return status, detail, current
