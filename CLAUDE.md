# Options Scout — project rules

A local web app that scans options data, shows **up to 5** ideas (calls or puts)
with analysis, and raises alerts. The human reviews each idea and enters it by
hand in Fidelity. The app is research only.

> This file replaces the earlier "Options Research & Signal Agent" CLAUDE.md
> (Polygon / $5,000 version). That version is in git history. The older code
> (`agent.py`, `server.py`, `src/`) is a separate, legacy app and does not follow
> these rules.

## Hard rules (never violate)

1. **No order placement, broker login, or broker website automation.** Ever.
2. **Stale or missing data means no recommendation** (the only exception is the
   clearly labelled watchlist mode). **Never pad the list to 5.**
3. Label demo data as **SYNTHETIC**. Label every idea as **not financial advice**.
4. Always show the reminder: **complete Deloitte independence checks and
   pre-clearance before any trade.**
5. API token comes **only** from the `MARKETDATA_TOKEN` environment variable.
   Never read it from a file, never log it, never send it to the browser.
6. Bind to **127.0.0.1 only**. Protect POST routes from other websites
   (CSRF token + Origin/Host checks).
7. Prefer **Python 3.11+ standard library** (plus `tzdata` on Windows). No other
   runtime dependencies.

## Modes

- `--demo`: synthetic data, no account needed. Labelled SYNTHETIC everywhere.
- `--watchlist`: delayed data (max 4 days old). Scans at startup and on Refresh.
  Output is "areas to look at", **not tradable prices**. No position logging,
  no price alerts.
- Default (live): real-time data, US market hours only, auto-scan every 15
  minutes plus Refresh.
- Refresh button: at most one scan every 30 seconds (enforced server-side).

## Data

- Market Data (`api.marketdata.app`), `Authorization: Bearer <token>`.
  Treat HTTP **200 and 203** as success (203 = cached/delayed data).
- Keep the data adapter swappable (`scout/providers/base.py` provider interface).
- Measure and display API credits used per scan.

## Starting rules (editable in `rules.toml`; these are untested guesses)

- Symbols: SPY, QQQ, IWM (SPX later). Top 5 ideas, max 2 per symbol.
- Account size: placeholder 25000. Max risk 1% per trade, 5% total open.
- Direction: price > SMA20 > SMA50 → calls; price < SMA20 < SMA50 → puts;
  otherwise no ideas for that symbol.
- Buying options: 14–45 DTE, delta 0.35–0.60, IV / 20-day realized vol ≤ 1.4.
- Liquidity: OI ≥ 500, volume ≥ 100, bid/ask spread ≤ 8% of mid,
  live quote age ≤ 20 minutes.
- Exits: +50% target, −35% stop, close at 7 DTE.
- VIX regimes: < 15 / 15–25 / > 25. No new long options above 30.
  No VIX value → no ideas.
- Optional second strategy (off by default): credit spreads, 21–45 DTE,
  short delta 0.10–0.20, $5 wide, take profit at 50% of credit, stop at a loss
  of 200% of credit, close at 10 DTE.

## Screen

Each idea shows: exact order text, limit price, contracts, max loss, target,
stop, days to expiry, delta, IV/realized, score, and why it was picked.
The page also shows the data timestamp, errors, and how many contracts each
filter rejected.

## Alerts (browser pop-ups)

- New idea; underlying moves 1%+; VIX regime change.
- For trades logged with "I entered this": target hit, stop hit, time exit,
  or "not monitored" when there is no fresh quote.

## Definition of done

- Unit tests for filters, sizing, and exits pass (`python -m unittest`).
- Demo runs and the page has been checked.
- README has Windows run steps.
- Untested parts are stated plainly.

## Project layout and commands

- Run: `python -m scout --demo` / `--watchlist` / (no flag = live). Windows: `py -m scout ...`.
- Tests: `python -m unittest discover -s tests -t .`
- App code is in `scout/`; rules in `rules.toml`; runtime data in `scout_data/` (git-ignored).
- The Settings panel (`/api/settings`, CSRF-protected) edits `rules.toml` in place; `config.validate`
  enforces the hard rules (max 5 ideas, refresh >= 30 s, watchlist <= 4 days, no 0DTE).
- `agent.py`, `server.py`, `src/` are the legacy app; don't mix them with Options Scout.

## Verified data facts (2026-12-03, re-check docs before relying on them)

- Market Data responses are parallel arrays; `s` is `ok` / `no_data` / `error`.
  204 = cache miss (mode=cached only). 404 with `no_data` = nothing for that symbol.
- Credits: `X-Api-Ratelimit-Consumed/Remaining/Limit/Reset` headers. Option chain =
  1 credit per contract returned with prices. Daily limits reset 9:30 AM ET.
- Free (100/day) and trial plans (Starter Trial 10,000/day) get only the last closed
  session; `mode=live` returns 402. Starter = 15-min delayed options; Trader = real-time.
- One IP at a time: a new IP gets 403 for ~5 minutes.
- No VIX/index endpoint at Market Data. VIX comes from Cboe (`cdn.cboe.com`, which redirects
  to `cdn-api.cboe.com`). The history CSV works; the intraday JSON was blocked by a
  Cloudflare check from a cloud sandbox and is untested from a home PC.
