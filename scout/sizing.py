"""Position sizing: how many contracts fit inside the risk limits."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import Rules

MULTIPLIER = 100


@dataclass
class Size:
    contracts: int
    risk_per_contract: float     # dollars used for the budget check
    max_loss: float              # dollars, worst case for the whole position
    reason: str                  # human explanation


def long_option_size(limit_price: float, rules: Rules, open_risk: float = 0.0) -> Size:
    """Size a bought call/put.

    Max loss of a long option is the premium paid. With risk_basis="stop" the budget
    uses premium x stop_pct instead (assumes the stop fills; a gap can lose more).
    """
    if limit_price <= 0:
        return Size(0, 0.0, 0.0, "no valid price")
    premium = limit_price * MULTIPLIER
    if rules.risk_basis == "stop":
        risk = premium * rules.stop_pct / 100.0
    else:
        risk = premium
    return _fit(risk, premium, rules, open_risk)


def credit_spread_size(credit: float, width: float, rules: Rules, open_risk: float = 0.0) -> Size:
    """Size a credit spread. Max loss per contract = (width - credit) x 100."""
    if credit <= 0 or credit >= width:
        return Size(0, 0.0, 0.0, "credit must be between 0 and the spread width")
    max_loss_per = (width - credit) * MULTIPLIER
    return _fit(max_loss_per, max_loss_per, rules, open_risk)


def _fit(risk_per_contract: float, max_loss_per_contract: float, rules: Rules, open_risk: float) -> Size:
    per_trade = rules.max_risk_per_trade
    remaining_total = max(0.0, rules.max_total_open_risk - open_risk)
    budget = min(per_trade, remaining_total)
    n = math.floor(budget / risk_per_contract + 1e-9) if risk_per_contract > 0 else 0
    if n <= 0:
        if remaining_total < per_trade and remaining_total < risk_per_contract:
            why = (f"total open risk cap: ${remaining_total:,.0f} left of "
                   f"${rules.max_total_open_risk:,.0f}")
        else:
            why = f"1 contract risks ${risk_per_contract:,.0f} > ${per_trade:,.0f} per-trade limit"
        return Size(0, risk_per_contract, 0.0, why)
    return Size(n, risk_per_contract, round(n * max_loss_per_contract, 2),
                f"{n} x ${risk_per_contract:,.0f} risk within ${budget:,.0f} budget")
