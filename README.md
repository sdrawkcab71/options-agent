# Options Scout

A local web app that scans SPY / QQQ / IWM options and shows **up to 5** call or
put ideas with the reasoning behind each one, plus browser alerts. You review each
idea and, if you choose, enter it **by hand in Fidelity**.

- **It never places orders, never logs in to a broker, never automates a broker website.**
- **Ideas are not financial advice.** The rules in `rules.toml` are untested starting guesses.
- **Before any trade: complete Deloitte independence checks and pre-clearance.**

Stale or missing data means no recommendation, and the list is never padded to 5.
"NO TRADE" is a normal result.

---

## Run it on Windows

### 1. Install Python 3.11 or newer (once)

Get it from python.org and tick **"Add python.exe to PATH"** during install, or in PowerShell:

```powershell
winget install Python.Python.3.12
```

Close and reopen PowerShell, then check:

```powershell
py --version
```

### 2. Install time zone data (once)

Windows has no built-in IANA time zone data, so Python needs the `tzdata` package. It's the only dependency.

```powershell
cd "C:\path\to\options-agent"
```

```powershell
py -m pip install -r requirements-scout.txt
```

### 3. Try the demo (no account needed)

```powershell
py -m scout --demo
```

Your browser opens `http://127.0.0.1:8765/`. Everything on the page is **SYNTHETIC**
(made up) and labelled that way. Press **Ctrl+C** in PowerShell to stop.

### 4. Add your Market Data token

Create a token in the Market Data dashboard (Generate New Token, then Copy; it is shown only once).
The app reads it **only** from the `MARKETDATA_TOKEN` environment variable:

```powershell
setx MARKETDATA_TOKEN "paste-your-token-here"
```

Close and reopen PowerShell so the new variable is visible. (To set it for the current window only:
`$env:MARKETDATA_TOKEN = "paste-your-token-here"`.) Never put the token in a file in this folder.

### 5. Watchlist mode (works on the free / trial plan)

```powershell
py -m scout --watchlist
```

Uses delayed data (at most 4 days old). Shows **areas to look at, not tradable prices**.
Scans at startup and when you press Refresh. No position logging and no price alerts.

### 6. Live mode (needs a paid plan, see below)

```powershell
py -m scout
```

Runs only during market hours (9:30-16:00 ET, trading days). Scans at startup, every
15 minutes, and on Refresh (at most one scan every 30 seconds).

### Options

| Flag | Meaning |
|---|---|
| `--demo` | synthetic data |
| `--watchlist` | delayed data, not tradable |
| `--port 8766` | use another port if 8765 is busy |
| `--rules myrules.toml` | use a different rules file |
| `--no-browser` | don't open a browser tab |

### Change the rules

Click **Settings** at the top of the page. Changed fields are highlighted, and the panel shows
the resulting dollar risk per trade and total. **Save** writes to `rules.toml` and keeps its
comments; the old file is saved as `scout_data/rules.backup.toml`. **Save & rescan** also starts
a scan (still limited to one every 30 s). Invalid values and anything that would break a
hard rule are refused and nothing is written: for example, more than 5 ideas, refresh under
30 s, watchlist data older than 4 days, or 0DTE. You can still edit `rules.toml` in a text
editor; the change applies on the next scan.

### Run the tests

```powershell
py -m unittest discover -s tests -t .
```

### Pop-up alerts

Click **Enable pop-ups** on the page and allow notifications. If Windows Focus Assist
or Do Not Disturb is on, Windows may hide them. Alerts also appear in the page.

Alerts: new idea, an underlying moving 1%+ (since the first scan or the last move alert),
a VIX regime change, and for trades you log with **I entered this**: target hit,
stop hit, time exit, or **not monitored** when there is no fresh quote.

---

## What your Market Data plan gives you (checked 2026-12-03)

| Plan | Credits | Data freshness | Works with |
|---|---|---|---|
| Free Forever | 100 / day | last closed session | `--watchlist` (about 1 scan a day: a scan costs 6 credits plus 1 per option contract returned) |
| Starter Trial (30 days, then Free) | 10,000 / day | last closed session | `--watchlist` |
| Starter (paid) | 10,000 / day | options 15 min delayed, stock prices real-time | live mode, but quotes arrive about 15 minutes old, close to the 20-minute limit |
| Trader (paid) | 100,000 / day | real-time options (OPRA) | live mode as intended |

Your new account is on the **Starter Trial**. In live mode it will (correctly) show
"no recommendations" because its data is from the previous session. Credits reset at
9:30 AM ET.

**One IP at a time:** Market Data blocks an account for about 5 minutes when requests
come from a new IP address (HTTP 403). The app shows the error and makes no recommendation.

**Credits per scan** are shown on the page. A scan costs about 1 credit per stock call
plus 1 credit per option contract returned. The `[data]` section of `rules.toml` keeps
the chain small (3 expirations, delta 0.30-0.65, only the side the trend points to).

## VIX

Market Data has no VIX endpoint, so VIX comes from Cboe's public files:
- intraday delayed quote (`cdn.cboe.com/.../_VIX.json`), used in live mode
- daily history CSV (`VIX_History.csv`), used in watchlist mode

Live mode requires a VIX reading less than 30 minutes old. **No usable VIX = no ideas.**

## How an idea is picked

1. VIX must be present and fresh. Above 30: no new long options.
2. Trend per symbol from completed daily closes: price > SMA20 > SMA50 means calls;
   price < SMA20 < SMA50 means puts; otherwise no ideas for that symbol.
3. Option filters (each contract counted under the first filter it fails, shown on the page):
   DTE 14-45, |delta| 0.35-0.60, has bid/ask, quote at most 20 min old, open interest 500+,
   volume 100+, bid/ask spread at most 8% of mid, IV / 20-day realized vol at most 1.4.
4. Score (0-100, a heuristic, untested): delta near the middle of the range,
   low IV/realized, tight spread, liquidity, DTE near 30, trend strength.
5. Ranking: top 5, at most 2 per symbol, already-logged trades skipped.
6. Sizing: risk per trade at most 1% of `account_size`, total open risk at most 5%
   (including trades you logged). With `risk_basis = "premium"` (default) the risk of a
   long option is the full premium, which is its true max loss.
7. Exits shown on each card: +50% target, -35% stop, close at 7 days to expiry.

Optional credit spreads (`[credit_spreads] enabled = true`): 21-45 DTE, short delta
0.10-0.20, $5 wide, take profit at 50% of the credit, stop when the loss is 200% of the credit, close at 10 DTE.

**Note on the placeholder $25,000 account:** 1% = $250. A single SPY or QQQ contract in
these delta and DTE ranges usually costs more than that, so most of them are rejected as
"too expensive for risk budget". Set `account_size` to your real number.

## Security

- The server binds to `127.0.0.1` only, so it can't be reached from other machines.
- POST requests need a per-run CSRF token, a matching `Origin`, JSON content type and a
  local `Host` header. Other websites can't trigger scans or log trades, and DNS rebinding is blocked.
- The token is read from the environment only, sent only in the `Authorization` header,
  and never logged or sent to the browser.

## Files

```
rules.toml               editable rules (untested guesses)
scout/                   the app (standard library only)
  providers/marketdata.py  Market Data adapter (swappable: see providers/base.py)
  providers/cboe_vix.py    VIX from Cboe
  providers/demo.py        SYNTHETIC data
  scanner.py filters.py sizing.py exits.py analysis.py alerts.py positions.py server.py
  static/                  page, script, styles
tests/                   unit tests
scout_data/              your logged trades (created at runtime, git-ignored)
```

`agent.py`, `server.py` and `src/` are the older Options Agent app and are not used by Options Scout.
