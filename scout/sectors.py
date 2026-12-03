"""Which sector ETF to compare each stock with (a rough proxy, not an official mapping).

Used only for the "market & sector" context on each idea. Unknown symbols get no sector.
"""
from __future__ import annotations

MARKET = "SPY"
INDEX_ETFS = ("SPY", "QQQ", "IWM")

SECTOR_NAMES = {
    "XLK": "Technology", "SMH": "Semiconductors", "XLC": "Communication services",
    "XLY": "Consumer discretionary", "XLP": "Consumer staples", "XLF": "Financials",
    "XLE": "Energy", "XLV": "Health care", "XLI": "Industrials", "XLU": "Utilities",
    "XLB": "Materials", "XLRE": "Real estate", "KRE": "Regional banks",
}

SECTOR_OF = {
    "AAPL": "XLK", "MSFT": "XLK", "CRM": "XLK", "ORCL": "XLK", "ADBE": "XLK", "PLTR": "XLK",
    "SHOP": "XLK", "IBM": "XLK", "CSCO": "XLK", "NOW": "XLK",
    "NVDA": "SMH", "AMD": "SMH", "AVGO": "SMH", "INTC": "SMH", "MU": "SMH", "QCOM": "SMH",
    "TSM": "SMH", "ARM": "SMH",
    "META": "XLC", "GOOGL": "XLC", "GOOG": "XLC", "NFLX": "XLC", "DIS": "XLC", "T": "XLC", "VZ": "XLC",
    "AMZN": "XLY", "TSLA": "XLY", "HD": "XLY", "F": "XLY", "GM": "XLY", "NKE": "XLY", "SBUX": "XLY",
    "MCD": "XLY", "LOW": "XLY",
    "KO": "XLP", "PEP": "XLP", "WMT": "XLP", "COST": "XLP", "PG": "XLP",
    "JPM": "XLF", "BAC": "XLF", "WFC": "XLF", "C": "XLF", "GS": "XLF", "MS": "XLF", "COIN": "XLF",
    "SOFI": "XLF", "V": "XLF", "MA": "XLF", "PYPL": "XLF",
    "XOM": "XLE", "CVX": "XLE", "COP": "XLE", "OXY": "XLE",
    "PFE": "XLV", "MRK": "XLV", "LLY": "XLV", "UNH": "XLV", "JNJ": "XLV", "ABBV": "XLV",
    "BA": "XLI", "UBER": "XLI", "CAT": "XLI", "GE": "XLI", "UPS": "XLI",
}


def sector_for(symbol: str) -> str | None:
    """Sector ETF for a stock; None for ETFs themselves and unknown names."""
    return SECTOR_OF.get(symbol)
