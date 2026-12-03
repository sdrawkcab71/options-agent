"""The provider interface the scanner depends on. Swap Market Data for another
vendor by writing a class with the same methods."""
from __future__ import annotations

from datetime import date
from typing import Protocol

from ..models import Candles, FetchStats, OptionContract, PriceQuote, VixReading


class DataError(Exception):
    """A data problem the user should see (bad token, no credits, no data...)."""


class Provider(Protocol):
    name: str
    synthetic: bool
    stats: FetchStats

    def begin_scan(self) -> None: ...

    def daily_candles(self, symbol: str, countback: int) -> Candles: ...

    def price(self, symbol: str) -> PriceQuote: ...

    def chain(self, symbol: str, side: str, dte_targets: list[int],
              delta_range: tuple[float, float]) -> list[OptionContract]: ...

    def option_quote(self, occ_symbol: str) -> OptionContract | None: ...

    def market_open(self, day: date) -> bool | None:
        """True/False if the provider knows whether `day` is a trading day, else None."""
        ...


class VixSource(Protocol):
    name: str

    def vix(self, want_intraday: bool) -> VixReading: ...
