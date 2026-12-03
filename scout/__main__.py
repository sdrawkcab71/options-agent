"""python -m scout [--demo | --watchlist] [--port 8765] [--rules rules.toml] [--no-browser]"""
from __future__ import annotations

import argparse
import sys

from .config import RulesError
from .providers.base import DataError
from .scanner import DEMO, LIVE, WATCHLIST


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scout", description=(
        "Options Scout: local research tool. It never places orders. Not financial advice."))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="SYNTHETIC data, no account needed")
    g.add_argument("--watchlist", action="store_true",
                   help="delayed data (max 4 days old); areas to look at, not tradable prices")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--rules", default=None, help="path to rules.toml (default: ./rules.toml)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    args = ap.parse_args(argv)

    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required (uses tomllib).")
        return 2

    mode = DEMO if args.demo else WATCHLIST if args.watchlist else LIVE
    from .server import App, serve
    try:
        if mode == DEMO:
            from .providers.demo import DemoProvider
            provider = DemoProvider()
            vix_source = provider
        else:
            from .providers.cboe_vix import CboeVix
            from .providers.marketdata import MarketDataProvider, token_from_env
            provider = MarketDataProvider(token_from_env())
            vix_source = CboeVix()
        app = App(mode, provider, vix_source, args.rules, args.port)
    except DataError as e:
        print(f"Cannot start: {e}\nSet it first, or run with --demo.")
        return 2
    except RulesError as e:
        print(f"Cannot start: {e}")
        return 2
    try:
        serve(app, open_browser=not args.no_browser)
    except OSError as e:
        print(f"Cannot listen on 127.0.0.1:{args.port}: {e}. Try --port 8766.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
