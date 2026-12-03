# Options Scout

A local web app that scans about 60 liquid US stocks and ETFs and shows **up to 10**
option ideas (long calls/puts and call/put debit spreads) with a thesis, timing,
limit price, size, exits and score for each one, plus browser alerts. You review each
idea and, if you choose, enter it **by hand in Fidelity**.

- **It never places orders, never logs in to a broker, never automates a broker website.**
- **Ideas are not financial advice.** The rules in `rules.toml` are untested starting guesses.
- **Before any trade: complete Deloitte independence checks and pre-clearance.**

Stale or missing data means no recommendation, and the list is never padded.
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
hard rule are refused and nothing is written: for example, more than 10 ideas, refresh under
30 s, watchlist data older than 4 days, or 0DTE. You can still edit `rules.toml` in a text
editor; the change applies on the next scan.

**Score weights** (Settings > Score weights) set how much each part counts. They are
relative: 25/20/20/15/10/10 and 50/40/40/30/20/20 give the same score. Set one to 0 to
ignore it. **Market & sector alignment** is 0 by default: each card still shows whether
the S&P 500 and the stock's sector ETF trend with or against the trade, but it only
changes the score if you give it a weight (10 is a reasonable start).

### My trades (trade journal)

The **My trades** tab is your own record of what you actually bought. It is saved only on
this PC in `scout_data/journal.db` (SQLite, built into Python; demo mode uses a separate
`journal_demo.db`). Three ways to add trades:

1. **I bought this** on an idea card: enter your actual fill price, contracts, date and fees.
2. **Paste orders**: copy order lines from Fidelity (Orders or Activity & Orders), or
   export your account history as CSV and paste it, or paste this app's order text.
   Click **Preview** first; nothing is saved until **Save to my trades**. Opening orders
   add trades; closing orders (Sell/Buy to Close, Expired) close the matching open trade
   and record the realized P&L. Cancelled orders are skipped, and pasting the same orders
   twice doesn't create duplicates. The parser is best effort: if it misreads something,
   delete that row and use the form.
3. **Add a trade**: a form for a single option or a 2-leg vertical spread.

Open trades show days left, max loss and (live/demo mode) the current value, P&L and
exit status. **Close** records your exit price (0 if it expired worthless); a partial
close splits the trade. The tiles show open risk, unrealized and realized P&L and your
win rate. **Export CSV** downloads everything. Open trades count toward your total open
risk cap, and the scanner won't recommend options you already hold.

Only single options and 2-leg vertical spreads are supported. Record assignments,
exercises and anything more complex by hand (or keep them out of the journal).

### Run the tests

```powershell
py -m unittest discover -s tests -t .
```

### Pop-up alerts

Click **Enable pop-ups** on the page and allow notifications. If Windows Focus Assist
or Do Not Disturb is on, Windows may hide them. Alerts also appear in the page.

Alerts: new idea, an underlying moving 1%+ (since the first scan or the last move alert),
a VIX regime change, and, in live and demo mode, for open trades in **My trades**: target
hit, stop hit, time exit, or **not monitored** when there is no fresh quote. Watchlist mode
uses delayed data, so it doesn't monitor your trades.

---

## What your Market Data plan gives you (checked 2026-12-03)

| Plan | Credits | Data freshness | Works with |
|---|---|---|---|
| Free Forever | 100 / day | last closed session | `--watchlist` with a **short** symbol list only (see below) |
| Starter Trial (30 days, then Free) | 10,000 / day | last closed session | `--watchlist` |
| Starter (paid) | 10,000 / day | options 15 min delayed, stock prices real-time | live mode, but quotes arrive about 15 minutes old, close to the 20-minute limit |
| Trader (paid) | 100,000 / day | real-time options (OPRA) | live mode as intended |

Your new account is on the **Starter Trial**. In live mode it will (correctly) show
"no recommendations" because its data is from the previous session. Credits reset at
9:30 AM ET.

**One IP at a time:** Market Data blocks an account for about 5 minutes when requests
come from a new IP address (HTTP 403). The app shows the error and makes no recommendation.

**Credits per scan** are shown on the page. A scan costs 1 credit per stock request
(price and daily candles for each symbol) plus 1 credit per option contract returned.
With the default ~60 symbols, expect roughly **1,500-3,000 credits per scan**: fine on the
10,000/day trial (a few Refreshes a day), far too much for the Free plan's 100/day. On
Free, cut `symbols` in Settings down to 3-5 names. `max_credits_per_scan` (default 4000)
stops fetching option chains once a scan has used that many credits; the page says which
symbols were skipped. The `[data]` section keeps chains small (3 expirations, delta
0.15-0.65, only the side the trend points to, and only for trending symbols).

## VIX

Market Data has no VIX endpoint, so VIX comes from Cboe's public files:
- intraday delayed quote (`cdn.cboe.com/.../_VIX.json`), used in live mode
- daily history CSV (`VIX_History.csv`), used in watchlist mode

Live mode requires a VIX reading less than 30 minutes old. **No usable VIX = no ideas.**

## How an idea is picked

This tries to follow how a disciplined options trader works: trade with the trend,
pick the structure by how expensive options are, avoid events, don't chase, size small.
**Every number is an untested guess and none of this is financial advice.**

1. **Market check.** VIX must be present and fresh. Above 30: no new outright long
   options (debit spreads are still allowed, since the sold leg offsets rich premium).
2. **Trend per name** from completed daily closes: price > SMA20 > SMA50 means calls;
   price < SMA20 < SMA50 means puts; otherwise nothing for that name. If price is more
   than 2 typical 20-day moves away from SMA20, it's "stretched" and skipped (don't chase).
3. **Events.** Single stocks: if Market Data returns an earnings date before expiry, that
   expiry is skipped. On the trial plan earnings dates are only available for AAPL, so
   the app also reads the options themselves: if implied vol jumps between two
   expirations (forward vol above 1.35x the nearer one), the later expiries probably
   contain an event and are skipped. Cards say "Earnings date not verified" when no date was available.
4. **Bought leg filters** (each contract counted under the first filter it fails):
   14-45 DTE, |delta| 0.35-0.60, bid/ask present, quote at most 20 min old (live), open
   interest 500+, volume 100+, bid/ask spread at most 8% of mid.
5. **Structure, by IV / 20-day realized vol:**
   - up to 1.4: buy the option outright, or a debit spread (the score favours the spread above 1.15);
   - 1.4-2.0: debit spread only: sell a further strike (delta 0.15-0.35, same expiry)
     to cut the cost; max profit must be at least the debit (reward/risk 1.0+);
   - above 2.0: premium too rich, no trade.
   The app picks the structure that fits your per-trade budget, then the higher score.
6. **Score** (0-100): trend 25%, volatility edge 20%, payoff (breakeven vs the expected
   move, reward/risk) 20%, liquidity 15%, days to expiry 10%, delta 10% by default
   (change them in Settings). Market & sector alignment is shown but weighted 0 unless you
   change it. News never changes the score.
7. **Ranking:** top 10, at most 1 per name, already-logged trades skipped.
8. **Sizing:** each idea is sized on its own at up to 5% of `account_size` ($250 on $5,000).
   The ideas are a **menu, not a portfolio**: if taking all of them would exceed the 15%
   total cap ($750, minus trades you've logged), the page says so. Pick the best few.
9. **Entry and exits on each card:** limit at mid, "don't pay above" mid + 3% (never above
   the natural price); take profit at +50%, stop at -35%, close by 7 days to expiry. For
   spreads these apply to the spread's value. Enter after 9:45 ET when spreads have settled.

Each card shows an order ticket laid out field by field (action, quantity, symbol,
expiration, strike, call/put, order type, limit, time in force), the key numbers, the
thesis (trend, volatility, payoff, events, liquidity, VIX), and a snapshot with the score
bars, market & sector alignment, and up to 3 recent headlines. For single stocks it also
reminds you to **check Deloitte's restricted entity list**.

**Market today** (top of the page): market tone (S&P 500 trend plus how many scanned
names are in up- vs downtrends), VIX, SPY / QQQ / IWM with day and 20-day change, the
trend of the sector ETFs behind today's ideas, and your open risk.

**News** comes from Market Data's news endpoint (marked beta in their docs; 1 credit per
idea, cached 30 minutes). Whether your plan includes it is not stated in their docs and
is **untested**; if it isn't included, the page says so and everything else works.
Headlines are context only; read the full story before trading.

Optional credit spreads (`[credit_spreads] enabled = true`): 21-45 DTE, short delta
0.10-0.20, $5 wide, take profit at 50% of the credit, stop when the loss is 200% of the credit, close at 10 DTE.

## Security

- The server binds to `127.0.0.1` only, so it can't be reached from other machines.
- POST requests need a per-run CSRF token, a matching `Origin`, JSON content type and a
  local `Host` header. Other websites can't trigger scans or log trades, and DNS rebinding is blocked.
- News headlines and pasted order text are shown as plain text (never run as code); news
  links open only if they are http(s). The CSV export escapes cells that start with `=`, `+`,
  `-` or `@` so spreadsheets don't run them as formulas.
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
  journal.py               trade journal (SQLite)
  order_import.py          reads pasted order text / Fidelity CSV
  sectors.py               stock -> sector ETF map for the market context
  static/                  page, script, styles
tests/                   unit tests
scout_data/              journal.db (your trades), backups (created at runtime, git-ignored)
```

`agent.py`, `server.py` and `src/` are the older Options Agent app and are not used by Options Scout.
