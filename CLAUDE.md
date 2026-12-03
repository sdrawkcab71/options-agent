# Options Scout — project rules

A local web app that scans options data, shows **up to 10** ideas (calls or puts)
with analysis, and raises alerts. The human reviews each idea and enters it by
hand in Fidelity. The app is research only.

> This file replaces the earlier "Options Research & Signal Agent" CLAUDE.md
> (Polygon / $5,000 version). That version is in git history. The older code
> (`agent.py`, `server.py`, `src/`) is a separate, legacy app and does not follow
> these rules.

## Hard rules (never violate)

1. **No order placement, broker login, or broker website automation.** Ever.
2. **Stale or missing data means no recommendation** (the only exception is the
   clearly labelled watchlist mode). **Never pad the list.** Hard cap: 10 ideas
   (raised from 5 at the user's request, 2026-12-03).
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
  Output is "areas to look at", **not tradable prices**. No price alerts and no
  position monitoring. The trade journal still works (the user records actual
  Fidelity fills; changed at the user's request 2026-12-03).
- Default (live): real-time data, US market hours only, auto-scan every 15
  minutes plus Refresh.
- Refresh button: at most one scan every 30 seconds (enforced server-side).

## Data

- Market Data (`api.marketdata.app`), `Authorization: Bearer <token>`.
  Treat HTTP **200 and 203** as success (203 = cached/delayed data).
- Keep the data adapter swappable (`scout/providers/base.py` provider interface).
- Measure and display API credits used per scan.

## Starting rules (editable in `rules.toml`; these are untested guesses)

- Universe: ~60 liquid optionable US stocks + ETFs (`[universe] symbols`, `etfs`).
  Single-stock ideas carry a "check Deloitte restricted list" tag.
- Top 10 ideas, max 1 per symbol. Ideas are a menu: each is sized on its own, with a
  note when taking them all would exceed the total open risk cap.
- Account size 5000. Max risk 5% per trade, 15% total open (logged positions count).
- Direction: price > SMA20 > SMA50 → calls; price < SMA20 < SMA50 → puts;
  otherwise no ideas for that symbol. Skip if price is > 2 typical moves from SMA20
  (don't chase).
- Bought leg: 14–45 DTE, delta 0.35–0.60.
- Structure by IV / 20-day realized vol: ≤ 1.4 both an outright long and a debit
  spread are candidates (the score favours spreads above 1.15); 1.4–2.0 debit spread
  only; > 2.0 no trade. Spread: sold leg delta 0.15–0.35, same expiry, reward/risk ≥ 1.
  Pick the structure that fits the per-trade budget, then the higher score.
- Events: skip expiries after a known earnings date, or where the ATM IV term structure
  implies an event (forward vol > 1.35× the near expiry).
- Entry: limit at mid; "don't pay above" = mid + 3%, never above the natural price.
- Liquidity: OI ≥ 500, volume ≥ 100, bid/ask spread ≤ 8% of mid,
  live quote age ≤ 20 minutes (both legs of a spread).
- Exits: +50% target, −35% stop, close at 7 DTE (on the spread value for spreads).
- VIX regimes: < 15 / 15–25 / > 25. Above 30: no new outright long options (debit
  spreads still allowed). No VIX value → no ideas.
- Credit budget: stop fetching chains past `max_credits_per_scan` (default 4000).
- Optional second strategy (off by default): credit spreads, 21–45 DTE,
  short delta 0.10–0.20, $5 wide, take profit at 50% of credit, stop at a loss
  of 200% of credit, close at 10 DTE.

## Screen

Each idea shows: an order ticket (action, quantity, symbol, expiration, strike,
call/put in separate boxes; order type, limit, time in force), max loss, target,
stop, days to expiry, delta, IV/realized, why it was picked, and a snapshot:
score bars per part, market & sector alignment (SPY + sector ETF trend) and
recent news headlines (display only; news never changes the score).
The page also shows a market snapshot (tone, VIX, SPY/QQQ/IWM, sectors), the data
timestamp, errors, and how many contracts each filter rejected.

## Trade journal ("My trades")

- SQLite at `scout_data/journal.db` (demo: `journal_demo.db`), stdlib `sqlite3`.
  Local only: never commit it, never send it anywhere (personal, compliance-sensitive).
- Trades come from "I bought this" on an idea, the manual form, or pasted order text /
  Fidelity CSV (`scout/order_import.py`, always previewed; duplicates skipped).
  Closing orders close the matching open trade (same symbol, expiry, sides and strikes).
- Open risk from the journal counts toward the total open risk cap; open legs are not
  recommended again.
- Score weights live in `[scoring]` (relative, normalised); `market_alignment` defaults
  to 0 (shown, not scored).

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
  enforces the hard rules (max 10 ideas, refresh >= 30 s, watchlist <= 4 days, no 0DTE).
- `agent.py`, `server.py`, `src/` are the legacy app; don't mix them with Options Scout.

## Verified data facts (2026-12-03, re-check docs before relying on them)

- Market Data responses are parallel arrays; `s` is `ok` / `no_data` / `error`.
  204 = cache miss (mode=cached only). 404 with `no_data` = nothing for that symbol.
- Credits: `X-Api-Ratelimit-Consumed/Remaining/Limit/Reset` headers. Option chain =
  1 credit per contract returned with prices. Daily limits reset 9:30 AM ET.
- News: `/v1/stocks/news/{symbol}/` (beta), 1 credit per call, parallel arrays `headline`,
  `source` (URL), `publicationDate` (unix seconds). Plan eligibility not stated in the docs.
- Free (100/day) and trial plans (Starter Trial 10,000/day) get only the last closed
  session; `mode=live` returns 402. Starter = 15-min delayed options; Trader = real-time.
- One IP at a time: a new IP gets 403 for ~5 minutes.
- No VIX/index endpoint at Market Data. VIX comes from Cboe (`cdn.cboe.com`, which redirects
  to `cdn-api.cboe.com`). The history CSV works; the intraday JSON was blocked by a
  Cloudflare check from a cloud sandbox and is untested from a home PC.
