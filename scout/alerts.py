"""Alert generation. Alerts are kept in memory and shown as browser pop-ups."""
from __future__ import annotations

import itertools
import threading
from collections import deque

from .clock import now_ny
from .models import ScanResult


class AlertBook:
    def __init__(self, keep: int = 200):
        self._items: deque = deque(maxlen=keep)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.ref_price: dict[str, float] = {}
        self.prev_regime: str | None = None
        self.prev_ideas: set[str] | None = None

    def add(self, kind: str, title: str, body: str) -> dict:
        with self._lock:
            a = {"id": next(self._ids), "kind": kind, "title": title, "body": body,
                 "time": now_ny().isoformat()}
            self._items.append(a)
            return a

    def since(self, after_id: int = 0) -> list[dict]:
        with self._lock:
            return [a for a in self._items if a["id"] > after_id]

    def recent(self, n: int = 30) -> list[dict]:
        with self._lock:
            return list(self._items)[-n:]


def scan_alerts(book: AlertBook, res: ScanResult, move_pct: float, price_alerts: bool) -> list[dict]:
    """Compare this scan with the previous one and add alerts."""
    out = []
    keys = {i.key for i in res.ideas}
    for idea in res.ideas:
        if book.prev_ideas is None or idea.key not in book.prev_ideas:
            label = "New area to look at" if not idea.tradable else "New idea"
            out.append(book.add("new_idea", f"{label}: {idea.underlying} {idea.strategy.replace('_', ' ')}",
                                f"{idea.order_text} | score {idea.score}"))
    # Only remember idea sets from scans that actually ran (a closed-market scan has none).
    if res.vix_regime is not None or res.ideas:
        book.prev_ideas = keys

    if res.vix_regime and book.prev_regime and res.vix_regime != book.prev_regime:
        out.append(book.add("vix_regime", f"VIX regime: {book.prev_regime} -> {res.vix_regime}",
                            f"VIX {res.vix.value:.2f} ({res.vix.source})"))
    if res.vix_regime:
        book.prev_regime = res.vix_regime

    if price_alerts:
        for sym, info in res.symbols.items():
            p = info.get("price")
            if p is None or info.get("status", "").startswith("stale"):
                continue
            ref = book.ref_price.get(sym)
            if ref is None:
                book.ref_price[sym] = p
                continue
            chg = (p / ref - 1) * 100
            if abs(chg) >= move_pct:
                out.append(book.add("move", f"{sym} moved {chg:+.2f}%",
                                    f"{ref:.2f} -> {p:.2f} since last move alert / first scan"))
                book.ref_price[sym] = p
    return out
