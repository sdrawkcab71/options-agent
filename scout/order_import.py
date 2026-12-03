"""Turn pasted order text into structured orders for the trade journal.

Accepted (best effort; always shown as a preview before anything is saved):
- this app's own order text ("Buy to Open 3 AVGO Jan 08 2027 22.5 Put, Limit $0.65, Day",
  "... 63/60 Put Debit Spread, Limit debit $0.82 ...")
- order lines copied from a broker's order status page, e.g.
  "Buy To Open 3 Contracts AVGO Jan 08 2027 $22.50 Put ... Filled at $0.65"
- a Fidelity account-history CSV export (columns like Run Date, Action, Symbol, Quantity,
  Price, Commission, Fees; option symbols like -AVGO270108P22.5)
- OCC option symbols (AVGO270108P00022500)

A fill price is preferred; if only a limit price is found it is used with a warning.
Cancelled or rejected orders are skipped. Nothing is ever sent anywhere.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date

MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
MAX_TEXT = 100_000
NUM = r"(\d+(?:\.\d+)?)"


@dataclass
class ParsedOrder:
    underlying: str = ""
    expiration: date | None = None
    legs: list = field(default_factory=list)     # [{action: BUY/SELL, side, strike}]
    qty: int = 1
    effect: str | None = None                    # "open" | "close" | None = not stated
    price: float | None = None                   # per share, net, >= 0
    price_kind: str = "none"                     # fill | limit | none
    traded_on: date | None = None
    fees: float = 0.0
    raw: str = ""
    warnings: list = field(default_factory=list)
    error: str | None = None

    def describe(self) -> str:
        if not self.legs or self.expiration is None:
            return self.raw[:80]
        legs = " / ".join(f"{'Buy' if leg['action'] == 'BUY' else 'Sell'} {leg['strike']:g} "
                          f"{leg['side'].title()}" for leg in self.legs)
        price = "no price" if self.price is None else f"${self.price:.2f}"
        when = f" on {self.traded_on.isoformat()}" if self.traded_on else ""
        return (f"{self.qty} x {self.underlying} {self.expiration:%b %d %Y} {legs} @ {price}"
                f"{' (limit)' if self.price_kind == 'limit' else ''}{when}")

    def to_json(self) -> dict:
        return {"underlying": self.underlying,
                "expiration": self.expiration.isoformat() if self.expiration else None,
                "legs": self.legs, "qty": self.qty, "effect": self.effect, "price": self.price,
                "price_kind": self.price_kind,
                "traded_on": self.traded_on.isoformat() if self.traded_on else None,
                "fees": self.fees, "raw": self.raw[:160], "warnings": self.warnings, "error": self.error,
                "summary": self.describe()}


# ---- contract patterns (applied to upper-cased text, in this order) ----------------------
_SPREAD_TEXT = re.compile(
    r"\b([A-Z]{1,6}(?:\.[A-Z])?)\s+([A-Z]{3})[A-Z]*\.?\s+(\d{1,2}),?\s+(\d{2,4})\s+\$?" + NUM +
    r"\s*/\s*\$?" + NUM + r"\s+(CALL|PUT)S?\s+(DEBIT|CREDIT)\s+SPREAD")
_TEXT = re.compile(
    r"\b([A-Z]{1,6}(?:\.[A-Z])?)\s+([A-Z]{3})[A-Z]*\.?[\s-]+(\d{1,2}),?[\s-]+(\d{2,4})\s+\$?" + NUM +
    r"\s+(CALL|PUT)\b")
_FID_DESC = re.compile(
    r"\b(CALL|PUT)\s*\(([A-Z]{1,6}(?:\.[A-Z])?)\)[^$\n]*?\b([A-Z]{3})\s+(\d{1,2})\s+(\d{2,4})\s+\$" + NUM)
_SYMBOL = re.compile(r"(?<![A-Z0-9])-?([A-Z]{1,6})(\d{6})([CP])(\d+(?:\.\d+)?)(?![\d.])")

_ACTION = re.compile(
    r"\b(?:YOU\s+)?(BUY|SELL|BOUGHT|SOLD)(?:\s+TO)?\s+(OPEN|CLOSE|OPENING|CLOSING)\b"
    r"|\b(BUY|SELL|BOUGHT|SOLD)\b|\b(EXPIRED|ASSIGNED|EXERCISED)\b")
_SKIP = re.compile(r"\bCANCEL+ED\b|\bCANCEL\b|\bREJECTED\b")
_QTY = [re.compile(r"\b(\d{1,4})\s+(?:CONTRACTS?|CONTRACT\(S\)|CTS?)\b"),
        re.compile(r"\bQ(?:UANTI)?TY\.?\s*:?\s*-?(\d{1,4})\b"),
        re.compile(r"\b(?:OPEN|CLOSE|OPENING|CLOSING)\s+(\d{1,4})\b(?!\s*[/.:])"),
        re.compile(r"\bFILLED\s+(\d{1,4})\b(?!\s*[/.:])"),
        re.compile(r"\b(?:BUY|SELL|BOUGHT|SOLD)\s+(\d{1,4})\b(?!\s*[/.:])")]
_FILL = [re.compile(r"\bFILLED\s+(?:\d{1,4}\s+(?:CONTRACTS?\s+)?)?(?:AT|@)\s*\$?" + NUM),
         re.compile(r"\b(?:FILL|FILLED|EXECUTION|EXECUTED)\s*(?:PRICE)?\s*(?:AT|@|:)\s*\$?" + NUM),
         re.compile(r"\b(?:AVG\.?|AVERAGE)\s*(?:FILL\s*)?PRICE\s*:?\s*\$?" + NUM),
         re.compile(r"@\s*\$?" + NUM)]
_LIMIT = [re.compile(r"\bLIMIT\s*(?:PRICE|DEBIT|CREDIT)?\s*(?:AT|OF|:)?\s*\$?" + NUM),
          re.compile(r"\bNET\s+(?:DEBIT|CREDIT)\s*(?:AT|OF|:)?\s*\$?" + NUM)]
_PRICE = re.compile(r"\bPRICE\s*:?\s*\$?" + NUM)
_FEES = re.compile(r"\b(?:COMMISSIONS?|FEES?)\s*:?\s*\$?" + NUM)
_DATES = [re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b"),
          re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"),
          re.compile(r"\b([A-Z]{3})[A-Z]*[- ](\d{1,2}),?[- ](\d{4})\b")]


def _year(y: str) -> int:
    n = int(y)
    return 2000 + n if n < 100 else n


def _mk_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _find_contracts(text: str) -> list[tuple[int, int, dict]]:
    """[(start, end, {underlying, expiration, legs-or-leg})] in text order; spans don't overlap."""
    found = []
    masked = text

    def take(m, info):
        nonlocal masked
        found.append((m.start(), m.end(), info))
        masked = masked[:m.start()] + " " * (m.end() - m.start()) + masked[m.end():]

    for m in list(_SPREAD_TEXT.finditer(masked)):
        mon = MONTHS.get(m.group(2))
        exp = mon and _mk_date(_year(m.group(4)), mon, int(m.group(3)))
        if not exp:
            continue
        side = m.group(7).lower()
        a, b = float(m.group(5)), float(m.group(6))
        first, second = ("BUY", "SELL") if m.group(8) == "DEBIT" else ("SELL", "BUY")
        take(m, {"underlying": m.group(1), "expiration": exp,
                 "legs": [{"action": first, "side": side, "strike": a},
                          {"action": second, "side": side, "strike": b}]})
    for pat, kind in ((_FID_DESC, "desc"), (_TEXT, "text"), (_SYMBOL, "sym")):
        for m in list(pat.finditer(masked)):
            if kind == "text":
                mon = MONTHS.get(m.group(2))
                exp = mon and _mk_date(_year(m.group(4)), mon, int(m.group(3)))
                und, strike, side = m.group(1), float(m.group(5)), m.group(6).lower()
                if und in MONTHS or und in ("TO", "OF", "AT", "OPEN", "CLOSE"):
                    continue
            elif kind == "desc":
                mon = MONTHS.get(m.group(3))
                exp = mon and _mk_date(_year(m.group(5)), mon, int(m.group(4)))
                und, strike, side = m.group(2), float(m.group(6)), m.group(1).lower()
            else:
                raw = m.group(2)
                exp = _mk_date(2000 + int(raw[:2]), int(raw[2:4]), int(raw[4:]))
                s = m.group(4)
                strike = int(s) / 1000.0 if len(s) == 8 and "." not in s else float(s)
                und, side = m.group(1), "call" if m.group(3) == "C" else "put"
            if not exp or strike <= 0:
                continue
            take(m, {"underlying": und, "expiration": exp, "leg": {"side": side, "strike": strike}})
    found.sort(key=lambda f: f[0])
    return found


def _action_at(text: str, pos: int) -> tuple[str | None, str | None, str | None]:
    """Nearest action phrase at or before `pos`: (BUY/SELL, open/close, special)."""
    best = None
    for m in _ACTION.finditer(text):
        if m.start() > pos:
            break
        best = m
    if best is None:
        return None, None, None
    if best.group(4):
        return None, "close", best.group(4)
    verb = best.group(1) or best.group(3)
    action = "BUY" if verb in ("BUY", "BOUGHT") else "SELL"
    eff = best.group(2)
    effect = None if eff is None else ("open" if eff.startswith("OPEN") else "close")
    return action, effect, None


def _mask(text: str, spans) -> str:
    for s, e, _ in spans:
        text = text[:s] + " " * (e - s) + text[e:]
    return text


def _first(patterns, text):
    for p in patterns:
        m = p.search(text)
        if m:
            return m
    return None


def _date_in(text: str) -> date | None:
    for i, p in enumerate(_DATES):
        m = p.search(text)
        if not m:
            continue
        if i == 0:
            d = _mk_date(_year(m.group(3)), int(m.group(1)), int(m.group(2)))
        elif i == 1:
            d = _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        else:
            mon = MONTHS.get(m.group(1))
            d = mon and _mk_date(int(m.group(3)), mon, int(m.group(2)))
        if d:
            return d
    return None


def _order_from_chunk(chunk: str, default_date: date | None) -> ParsedOrder | None:
    up = chunk.upper()
    spans = _find_contracts(up)
    if not spans:
        return None
    o = ParsedOrder(raw=" ".join(chunk.split()))
    rest = _mask(up, spans)
    if _SKIP.search(rest) and "FILLED" not in rest:
        o.error = "cancelled/rejected order: skipped"
        o.underlying = spans[0][2]["underlying"]
        return o
    if "PARTIAL" in rest:
        o.warnings.append("partially filled: check the quantity")
    legs, effects, specials = [], set(), set()
    first = spans[0][2]
    o.underlying, o.expiration = first["underlying"], first["expiration"]
    for start, _, info in spans:
        if info["underlying"] != o.underlying or info["expiration"] != o.expiration:
            o.error = "legs with different symbols or expirations in one order: add it manually"
            return o
        action, effect, special = _action_at(up, start)
        if effect:
            effects.add(effect)
        if special:
            specials.add(special)
        if "legs" in info:
            if action is not None and effect == "close" and len(spans) == 1:
                # closing a spread written as "Sell to Close ... Debit Spread": legs flip
                legs = [{**leg, "action": "SELL" if leg["action"] == "BUY" else "BUY"} for leg in info["legs"]]
            else:
                legs = [dict(leg) for leg in info["legs"]]
        else:
            legs.append({"action": action, **info["leg"]})
    o.effect = effects.pop() if len(effects) == 1 else None
    if len(effects) > 1:
        o.error = "mixed open and close legs in one order: add it manually"
        return o
    if specials & {"ASSIGNED", "EXERCISED"}:
        o.error = "assignment/exercise: record it manually"
        return o
    if "EXPIRED" in specials:
        o.price, o.price_kind = 0.0, "fill"
    if any(leg["action"] is None for leg in legs):
        if o.effect == "close" or specials:
            for leg in legs:
                leg["action"] = leg["action"] or "SELL"      # only sides/strikes matter for a close
        else:
            o.error = "could not tell buy from sell"
            return o
    o.legs = legs
    m = _first(_QTY, rest)
    if m:
        o.qty = int(m.group(1))
    else:
        o.warnings.append("quantity not found: assumed 1")
    if o.price is None:
        m = _first(_FILL, rest)
        if m:
            o.price, o.price_kind = float(m.group(1)), "fill"
        else:
            m = _first(_LIMIT, rest) or _PRICE.search(rest)
            if m:
                o.price, o.price_kind = float(m.group(1)), "limit"
                o.warnings.append("used the limit price (no fill price found): edit if your fill differed")
    o.fees = round(sum(float(x) for x in _FEES.findall(rest)), 2)
    o.traded_on = _date_in(rest) or default_date
    if o.qty < 1:
        o.error = "quantity must be 1 or more"
    return o


# ---- CSV (account history export) --------------------------------------------------------
def _parse_csv(lines: list[str], header_idx: int) -> list[ParsedOrder]:
    reader = csv.reader(io.StringIO("\n".join(lines[header_idx:])))
    header = [h.strip().upper() for h in next(reader)]

    def col(*names):
        for n in names:
            for i, h in enumerate(header):
                if h == n or h.startswith(n + " ("):
                    return i
        for n in names:
            for i, h in enumerate(header):
                if n in h:
                    return i
        return None

    c_date, c_action = col("RUN DATE", "TRADE DATE", "DATE"), col("ACTION")
    c_sym, c_desc = col("SYMBOL"), col("DESCRIPTION")
    c_qty, c_price = col("QUANTITY", "QTY"), col("PRICE")
    c_comm, c_fees = col("COMMISSION"), col("FEES")
    out = []
    for row in reader:
        if not row or all(not x.strip() for x in row):
            continue

        def cell(i):
            return row[i].strip() if i is not None and i < len(row) else ""

        text = " ".join(x for x in (cell(c_action), cell(c_desc), cell(c_sym)) if x)
        up = text.upper()
        spans = _find_contracts(cell(c_sym).upper()) or _find_contracts(up)
        if not spans:
            continue
        info = spans[0][2]
        o = ParsedOrder(raw=" ".join(text.split()), underlying=info["underlying"],
                        expiration=info["expiration"])
        action, effect, special = _action_at(cell(c_action).upper() or up, 10 ** 6)
        o.effect = effect
        if special in ("ASSIGNED", "EXERCISED"):
            o.error = "assignment/exercise: record it manually"
        if special == "EXPIRED":
            o.price, o.price_kind = 0.0, "fill"
        leg = info.get("leg")
        if leg is None:
            o.legs = info["legs"]
        else:
            if action is None and not special:
                o.error = "could not tell buy from sell"
            o.legs = [{"action": action or "SELL", **leg}]
        try:
            o.qty = abs(int(round(float(cell(c_qty).replace(",", ""))))) if cell(c_qty) else 1
        except ValueError:
            o.qty = 1
        if o.price is None:
            try:
                o.price, o.price_kind = abs(float(cell(c_price).replace("$", "").replace(",", ""))), "fill"
            except ValueError:
                o.error = o.error or "no price in this row"
        fees = 0.0
        for c in (c_comm, c_fees):
            try:
                fees += abs(float(cell(c).replace("$", "").replace(",", ""))) if cell(c) else 0.0
            except ValueError:
                pass
        o.fees = round(fees, 2)
        o.traded_on = _date_in(cell(c_date).upper())
        out.append(o)
    return out


# ---- entry point ---------------------------------------------------------------------------
def parse_orders(text: str, today: date | None = None) -> list[ParsedOrder]:
    text = (text or "")[:MAX_TEXT].replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    for i, line in enumerate(lines[:50]):
        u = line.upper()
        if "," in line and "ACTION" in u and "SYMBOL" in u:
            return _combine(_parse_csv(lines, i))
    # free text: one chunk per order. A new chunk starts at a line with an action word,
    # or a date-only line, once the current chunk already holds a contract.
    chunks, cur = [], []
    for line in lines:
        if not line.strip():
            continue
        u = line.upper()
        starts = bool(_ACTION.search(u)) or (_date_in(u) is not None and not _find_contracts(u)
                                             and len(u.split()) <= 6)
        if cur and starts and _find_contracts(" ".join(cur).upper()):
            chunks.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        chunks.append("\n".join(cur))
    orders = []
    for ch in chunks:
        # several separate orders on one line ("Buy to Open ... ; Buy to Open ...")
        o = _order_from_chunk(ch, None)
        if o is not None:
            orders.append(o)
    return _combine(orders)


def _combine(orders: list[ParsedOrder]) -> list[ParsedOrder]:
    """Two adjacent single-leg rows of the same order (same day, symbol, expiry, quantity,
    open/close; one bought, one sold, same side) become one vertical spread."""
    out: list[ParsedOrder] = []
    i = 0
    while i < len(orders):
        a = orders[i]
        b = orders[i + 1] if i + 1 < len(orders) else None
        if (b is not None and not a.error and not b.error and len(a.legs) == 1 and len(b.legs) == 1
                and a.underlying == b.underlying and a.expiration == b.expiration and a.qty == b.qty
                and a.effect == b.effect and a.traded_on == b.traded_on
                and a.legs[0]["side"] == b.legs[0]["side"] and a.legs[0]["strike"] != b.legs[0]["strike"]
                and {a.legs[0]["action"], b.legs[0]["action"]} == {"BUY", "SELL"}
                and a.price is not None and b.price is not None):
            buy, sell = (a, b) if a.legs[0]["action"] == "BUY" else (b, a)
            o = ParsedOrder(underlying=a.underlying, expiration=a.expiration, qty=a.qty, effect=a.effect,
                            traded_on=a.traded_on, raw=a.raw + " | " + b.raw,
                            legs=[a.legs[0], b.legs[0]],
                            price=round(abs(buy.price - sell.price), 4),
                            price_kind="limit" if "limit" in (a.price_kind, b.price_kind) else "fill",
                            fees=round(a.fees + b.fees, 2), warnings=a.warnings + b.warnings)
            o.warnings.append("two legs combined into one spread (net price): check it")
            out.append(o)
            i += 2
            continue
        out.append(a)
        i += 1
    return out
