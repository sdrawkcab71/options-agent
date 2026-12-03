"use strict";
// Options Scout front end. Plain JS, no external libraries. All data is inserted
// with textContent (never innerHTML) so nothing from the data feed can run as code.

const CSRF = document.querySelector('meta[name="csrf-token"]').content;
let lastAlertId = null;
let state = null;
let activeTab = "ideas";
const sig = {ideas: null, trades: null, details: null, alerts: null};

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return n;
}
const $ = (id) => document.getElementById(id);
const isNum = (x) => x !== null && x !== undefined && x !== "" && isFinite(Number(x));
const money = (x) => !isNum(x) ? "-" : (Number(x) < 0 ? "-$" : "$") + Math.abs(Number(x)).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
const pnl = (x) => !isNum(x) ? "-" : (Number(x) > 0 ? "+" : "") + money(x);
const num = (x, d = 2) => !isNum(x) ? "-" : Number(x).toFixed(d);
const pct = (x, d = 1) => !isNum(x) ? "-" : (Number(x) * 100).toFixed(d) + "%";
const spct = (x, d = 1) => !isNum(x) ? "-" : (Number(x) > 0 ? "+" : "") + (Number(x) * 100).toFixed(d) + "%";
const signCls = (x) => !isNum(x) || Number(x) === 0 ? "" : Number(x) > 0 ? "pos" : "neg";
function when(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString("en-US", {timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}) + " ET";
}
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function dayText(iso) {                     // "2027-01-08" -> "Jan 08 2027" (no Date(): no time-zone shift)
  if (!iso) return "-";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return `${MONTHS[m - 1]} ${String(d).padStart(2, "0")} ${y}`;
}
function todayISO() {                       // today in New York as YYYY-MM-DD
  return new Intl.DateTimeFormat("en-CA", {timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit"}).format(new Date());
}
function daysLeft(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const [ty, tm, td] = todayISO().split("-").map(Number);
  return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(ty, tm - 1, td)) / 86400000);
}
const STRAT = {
  long_call: "Long call", long_put: "Long put", short_call: "Short call", short_put: "Short put",
  call_debit_spread: "Call debit spread", put_debit_spread: "Put debit spread",
  call_credit_spread: "Call credit spread", put_credit_spread: "Put credit spread",
};
const stratLabel = (s) => STRAT[s] || s.replace(/_/g, " ");
const isCreditStrat = (s) => s.endsWith("credit_spread") || s.startsWith("short_");

async function post(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-CSRF-Token": CSRF},
    body: JSON.stringify(body || {}),
    credentials: "same-origin",
  });
  let data = {};
  try { data = await r.json(); } catch (e) { /* ignore */ }
  return {ok: r.ok, status: r.status, data};
}

function toast(title, body) {
  const t = el("div", {class: "toast"}, el("b", {}, title), body || "");
  $("toasts").append(t);
  setTimeout(() => t.remove(), 8000);
}

function popup(a) {
  const prefix = state && state.synthetic ? "[SYNTHETIC] " : "";
  if ("Notification" in window && Notification.permission === "granted") {
    try { new Notification(prefix + a.title, {body: a.body + "\nNot financial advice.", tag: "scout-" + a.id}); } catch (e) { /* ignore */ }
  }
  toast(prefix + a.title, a.body);
}

// A form inside this element is open or being typed in: don't re-render it under the user.
const busy = (root) => !!root.querySelector(".inline-form, input:focus, select:focus, textarea:focus");

// ---------- header, banners, market ------------------------------------------
function renderTop(s) {
  const pill = $("mode-pill");
  pill.textContent = s.mode.toUpperCase();
  pill.className = "pill " + s.mode;
  const b = $("mode-banner");
  if (s.mode === "demo") {
    b.className = "banner synthetic";
    b.textContent = "DEMO MODE: all prices, quotes, news and VIX values on this page are SYNTHETIC (made up). Do not trade from them.";
  } else if (s.mode === "watchlist") {
    b.className = "banner watchlist";
    b.textContent = "WATCHLIST MODE: delayed data (up to 4 days old). Ideas are areas to look at, NOT tradable prices: get a live quote in Fidelity first.";
  } else {
    b.className = "banner hidden";
  }
  const r = s.result;
  const meta = $("scan-meta");
  meta.replaceChildren();
  if (s.scanning) meta.append(el("span", {class: "live-dot"}), "Scanning...");
  else if (r) {
    meta.append("Last scan " + when(r.finished || r.started));
    const st = r.stats;
    let c = ` | ${st.credits.toLocaleString()} credits` + (s.synthetic ? " (simulated)" : "");
    if (st.credits_remaining !== null) c += `, ${st.credits_remaining.toLocaleString()} left today`;
    meta.append(c);
    if (s.mode === "live") meta.append(s.market_open_now ? (s.next_auto_scan_seconds !== null ? ` | next in ${Math.ceil(s.next_auto_scan_seconds / 60)} min` : "") : " | market closed");
  } else meta.append("No scan yet");
  const btn = $("refresh-btn");
  btn.disabled = s.scanning || s.refresh_wait > 0;
  btn.textContent = s.scanning ? "Scanning..." : s.refresh_wait > 0 ? `Refresh (${Math.ceil(s.refresh_wait)}s)` : "Refresh";
  renderList("errors", r ? r.errors : []);
  renderList("notes", r ? r.notes : []);
}

function renderList(id, items) {
  const box = $(id);
  box.replaceChildren();
  box.classList.toggle("hidden", !items || !items.length);
  if (items && items.length) box.append(el("ul", {}, items.map((t) => el("li", {}, t))));
}

const ARROW = {up: "▲", down: "▼", flat: "▬", unknown: "?"};
const TREND = {up: "Uptrend", down: "Downtrend", flat: "No clear trend", unknown: "Unknown"};
const INDEX_NAME = {SPY: "S&P 500", QQQ: "Nasdaq 100", IWM: "Russell 2000"};

function tile(label, main, sub, cls) {
  return el("div", {class: "tile " + (cls || "")}, el("div", {class: "tile-label"}, label),
    el("div", {class: "tile-main"}, main), sub ? el("div", {class: "tile-sub"}, sub) : null);
}

function renderMarket(s) {
  const r = s.result;
  const box = $("market");
  box.replaceChildren();
  const m = (r && r.market) || {};
  const tone = m.tone || (r ? "Not enough data" : "Waiting for first scan");
  const toneCls = /bullish/i.test(tone) ? "good" : /bearish/i.test(tone) ? "bad" : "neutral";
  box.append(tile("Market tone", tone, m.breadth ? `${m.breadth.up} up / ${m.breadth.down} down of ${m.breadth.total} names` : "", "tone " + toneCls));
  if (r && r.vix) {
    const reg = r.vix_regime || "unusable";
    box.append(tile("VIX (fear gauge)", num(r.vix.value), `${reg} | ${r.vix.source}`, "vix-" + reg));
  } else box.append(tile("VIX (fear gauge)", "none", "no VIX = no ideas", "bad"));
  for (const i of (m.indices || [])) {
    box.append(tile(`${i.symbol} (${INDEX_NAME[i.symbol] || ""})`,
      el("span", {}, num(i.price), " ", el("span", {class: "trend-" + i.trend, title: TREND[i.trend]}, ARROW[i.trend])),
      el("span", {}, el("span", {class: signCls(i.chg1d)}, spct(i.chg1d)), " day | ", el("span", {class: signCls(i.ret20)}, spct(i.ret20)), " 20d")));
  }
  const used = s.open_risk || 0, cap = s.rules.max_total_open_risk;
  box.append(tile("Your open risk", money(used), `of ${money(cap)} cap | ${money(s.rules.max_risk_per_trade)} per trade`, used > cap ? "bad" : ""));
  $("market-tone-detail").textContent = m.tone_detail || "";
  const chips = $("sectors");
  chips.replaceChildren();
  const secs = m.sectors || [];
  if (secs.length) chips.append(el("span", {class: "muted small"}, "Sectors:"));
  for (const sct of secs) {
    chips.append(el("span", {class: "chip trend-" + sct.trend, title: `${sct.name}: ${TREND[sct.trend]}`},
      `${sct.symbol} ${ARROW[sct.trend]} `, el("span", {class: signCls(sct.ret20)}, spct(sct.ret20)), " 20d"));
  }
}

// ---------- tabs --------------------------------------------------------------
function showTab(name) {
  activeTab = name;
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  for (const p of document.querySelectorAll(".tabpane")) p.classList.toggle("hidden", p.id !== "tab-" + name);
  if (state) render(state);
}
for (const b of document.querySelectorAll(".tab")) b.addEventListener("click", () => showTab(b.dataset.tab));

// ---------- order ticket ------------------------------------------------------
function copyable(text, what) {
  return {title: "Click to copy", onclick: () => {
    if (navigator.clipboard) navigator.clipboard.writeText(String(text)).then(() => toast("Copied " + what, String(text)));
  }};
}
function tField(label, value, cls, copyText) {
  const v = el("div", Object.assign({class: "tv " + (cls || "")}, copyText !== undefined ? copyable(copyText, label.toLowerCase()) : {}), value);
  return el("div", {class: "tf"}, el("div", {class: "tl"}, label), v);
}
function orderTicket(idea) {
  const watch = !idea.tradable;
  const isCredit = idea.strategy.endsWith("credit_spread");
  const isSpread = idea.strategy.includes("spread");
  const exp = dayText(idea.expiration);
  const ticket = el("div", {class: "ticket" + (watch ? " watch" : "")});
  ticket.append(el("div", {class: "ticket-head"},
    el("b", {}, watch ? "Order ticket (reference only: delayed data)" : "Order ticket"),
    el("span", {}, isSpread ? "Multi-leg option, 2 legs, same expiration" : "Single option"),
    el("span", {class: "hint"}, "Click a value to copy it")));
  idea.legs.forEach((l, n) => ticket.append(el("div", {class: "trow"},
    isSpread ? tField("Leg", String(n + 1), "small") : null,
    tField("Action", l.action === "BUY" ? "Buy To Open" : "Sell To Open", l.action === "BUY" ? "buy" : "sell"),
    tField("Quantity", String(idea.contracts), "big", idea.contracts),
    tField("Symbol", idea.underlying, "big", idea.underlying),
    tField("Expiration", exp, "big", exp),
    tField("Strike", Number(l.strike).toFixed(2), "big", Number(l.strike).toFixed(2)),
    tField("Call / Put", l.side === "call" ? "CALL" : "PUT", "cp " + l.side))));
  const limit = num(idea.limit_price);
  ticket.append(el("div", {class: "trow"},
    tField("Order type", isSpread ? (isCredit ? "Net Credit (limit)" : "Net Debit (limit)") : "Limit"),
    tField(watch ? "Limit (reference)" : (isSpread ? (isCredit ? "Limit credit" : "Limit debit") : "Limit price"), "$" + limit, "big price", limit),
    isNum(idea.max_entry) && !isCredit ? tField("Don't pay above", "$" + num(idea.max_entry)) : null,
    tField("Time in force", "Day"),
    tField("Max loss", money(idea.max_loss), "loss")));
  return ticket;
}

// ---------- idea cards --------------------------------------------------------
const PART_NAMES = {"trend": "Trend", "vol edge": "Volatility edge", "payoff": "Payoff", "liquidity": "Liquidity",
  "dte": "Days to expiry", "delta": "Delta", "market": "Market & sector", "credit/width": "Credit / width"};

function scoreClass(x) { return x >= 70 ? "hi" : x >= 50 ? "mid" : "lo"; }
const alignCls = (label) => "align " + String(label || "").replace(/ /g, "-");

function snapshot(idea) {
  const box = el("div", {class: "snapshot"});
  const parts = idea.score_parts || {};
  const weights = idea.score_weights || {};
  const tot = Object.values(weights).reduce((a, b) => a + b, 0) || 1;
  box.append(el("div", {class: "snap-head"}, el("b", {}, "Score"),
    el("span", {class: "score-big " + scoreClass(idea.score)}, num(idea.score, 0)), el("span", {class: "muted small"}, "/ 100")));
  const bars = el("div", {class: "bars"});
  for (const [k, v] of Object.entries(parts)) {
    const w = weights[k] || 0;
    const fill = el("div", {class: "bar-fill " + (v >= 0.7 ? "hi" : v >= 0.4 ? "mid" : "lo")});
    fill.style.width = Math.round(v * 100) + "%";
    bars.append(el("div", {class: "bar-row" + (w ? "" : " off"),
      title: w ? `${Math.round(v * 100)} of 100; counts ${Math.round(w / tot * 100)}% of the score` : "weight 0: shown, not scored (change in Settings)"},
      el("span", {class: "bar-label"}, PART_NAMES[k] || k),
      el("div", {class: "bar"}, fill),
      el("span", {class: "bar-val"}, w ? `${Math.round(w / tot * 100)}%` : "off")));
  }
  box.append(bars, el("div", {class: "muted tiny"}, "Bar = how good this part is. % = its weight (Settings > Score weights)."));
  const mk = idea.market || {};
  if ((mk.lines || []).length) {
    box.append(el("div", {class: "snap-sub"}, "Market & sector ", el("span", {class: alignCls(mk.label)}, mk.label || "")));
    box.append(el("ul", {class: "snap-list"}, mk.lines.map((t) => el("li", {class: /AGAINST/.test(t) ? "against" : /with the trade/.test(t) ? "with" : ""}, t))));
  }
  box.append(el("div", {class: "snap-sub"}, "News"));
  const news = idea.news || [];
  if (!news.length) box.append(el("div", {class: "muted small"}, "No recent headlines (or news is off / not on your plan)."));
  else box.append(el("ul", {class: "news"}, news.map((n) => el("li", {},
    n.url ? el("a", {href: n.url, target: "_blank", rel: "noopener noreferrer"}, n.headline) : n.headline,
    el("div", {class: "muted tiny"}, [n.source, n.published ? when(n.published) : ""].filter(Boolean).join(" | "))))));
  return box;
}

function keyNumbers(idea, s) {
  const isSpread = idea.strategy.includes("spread");
  const k = (label, value, cls) => el("div", {class: "kn " + (cls || "")}, el("span", {}, label), el("b", {}, value));
  return el("div", {class: "keynums"},
    k("Max loss", money(idea.max_loss), "neg"),
    k("Max profit", isNum(idea.max_profit) ? money(idea.max_profit) : "open-ended", "pos"),
    isNum(idea.reward_risk) ? k("Reward / risk", num(idea.reward_risk, 1) + "x") : null,
    isNum(idea.breakeven) ? k("Breakeven", num(idea.breakeven) + (idea.underlying_price ? ` (${spct(idea.breakeven / idea.underlying_price - 1)})` : "")) : null,
    k(isSpread ? "Take profit at" : `Target (+${s.rules.target_pct}%)`, money(idea.target_price), "pos"),
    k(isSpread ? "Stop at" : `Stop (-${s.rules.stop_pct}%)`, money(idea.stop_price), "neg"),
    k("Exit by", dayText(idea.time_exit_date)));
}

function fullAnalysis(idea) {
  const isCredit = idea.strategy.endsWith("credit_spread");
  const isSpread = idea.strategy.includes("spread");
  const grid = el("div", {class: "grid"});
  const cell = (label, value) => grid.append(el("div", {}, el("span", {}, label), value));
  cell("Underlying price", num(idea.underlying_price));
  if (idea.expected_move) cell("Expected move to expiry", "+/-" + num(idea.expected_move) + " (1 s.d.)");
  cell("Days to expiry", idea.dte);
  cell(isCredit ? "Short delta" : (isSpread ? "Bought leg delta" : "Delta"), num(idea.delta, 2));
  cell("IV / realized vol", idea.iv_to_realized === null ? "n/a" : num(idea.iv_to_realized, 2) + "x");
  cell("Bid/ask spread", num(idea.spread_pct, 1) + "% of mid");
  cell("Open interest / volume", `${(idea.open_interest || 0).toLocaleString()} / ${(idea.volume || 0).toLocaleString()}`);
  if (idea.earnings) cell("Earnings", idea.earnings);
  cell("Quote time", when(idea.quote_time));
  cell("Option symbols", idea.legs.map((l) => `${l.action} ${l.symbol}`).join(" / "));
  return el("details", {class: "analysis"},
    el("summary", {}, "Timing, exit plan & full analysis"),
    idea.timing && idea.timing.length ? [el("h4", {}, "Timing & exits"), el("ul", {class: "why"}, idea.timing.map((w) => el("li", {}, w)))] : null,
    el("h4", {}, "Details"), grid,
    el("div", {class: "order"}, el("code", {}, idea.order_text),
      idea.tradable ? el("button", {type: "button", onclick: () => {
        if (navigator.clipboard) navigator.clipboard.writeText(idea.order_text).then(() => toast("Copied", "Order text copied. Enter it yourself in Fidelity."));
      }}, "Copy text") : null));
}

function boughtForm(idea, holder) {
  const isCredit = idea.strategy.endsWith("credit_spread");
  const f = el("form", {class: "inline-form"});
  const fill = el("input", {type: "number", step: "0.01", min: "0.01", required: true, value: idea.tradable ? num(idea.limit_price) : ""});
  const qty = el("input", {type: "number", step: "1", min: "1", required: true, value: idea.contracts});
  const day = el("input", {type: "date", value: todayISO()});
  const fees = el("input", {type: "number", step: "0.01", min: "0", value: "0"});
  const notes = el("input", {type: "text", maxlength: "500", placeholder: "optional"});
  f.append(
    el("label", {}, isCredit ? "Credit received (per share)" : "Your fill price (per share)", fill),
    el("label", {}, "Contracts", qty), el("label", {}, "Date", day), el("label", {}, "Fees ($)", fees),
    el("label", {class: "grow"}, "Notes", notes),
    el("button", {type: "submit", class: "primary"}, "Save to My trades"),
    el("button", {type: "button", class: "ghost", onclick: () => holder.replaceChildren()}, "Cancel"));
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const r = await post("/api/positions", {idea_key: idea.key, fill_price: fill.value, contracts: qty.value,
      opened_on: day.value, fees: fees.value, notes: notes.value});
    if (r.ok) { toast("Saved", `${idea.underlying} added to My trades.`); holder.replaceChildren(); sig.trades = null; poll(); }
    else toast("Not saved", r.data.error || ("HTTP " + r.status));
  });
  return f;
}

function ideaCard(idea, s) {
  const watch = !idea.tradable;
  const single = idea.asset_type === "Single stock";
  const unverified = (idea.earnings || "").startsWith("NOT VERIFIED");
  const label = idea.strategy_label || stratLabel(idea.strategy);
  const card = el("article", {class: "card" + (s.synthetic ? " synthetic" : "") + (watch ? " watch" : ""), id: "idea-" + idea.rank});
  card.append(el("div", {class: "card-head"},
    el("div", {class: "title"},
      el("span", {class: "rank"}, "#" + idea.rank),
      el("span", {class: "sym"}, idea.underlying),
      el("span", {class: "strat " + idea.side}, label),
      el("span", {class: "muted"}, `${dayText(idea.expiration)} (${idea.dte} days)`)),
    el("div", {class: "tags"},
      s.synthetic ? el("span", {class: "tag synth"}, "SYNTHETIC") : null,
      watch ? el("span", {class: "tag warn"}, "DELAYED: NOT TRADABLE") : null,
      el("span", {class: "tag" + (single ? " warn" : "")}, single ? "Single stock: check Deloitte restricted list" : "ETF"),
      unverified ? el("span", {class: "tag nfa"}, "Earnings date not verified") : null,
      el("span", {class: "tag nfa"}, "Not financial advice"))));
  const thesis = el("div", {class: "thesis"}, el("h4", {}, "Why this trade"), el("ul", {class: "why"}, idea.why.map((w) => el("li", {}, w))));
  card.append(el("div", {class: "card-body"}, el("div", {class: "card-main"}, orderTicket(idea), keyNumbers(idea, s), thesis), snapshot(idea)));
  card.append(fullAnalysis(idea));
  const holder = el("div", {class: "holder"});
  card.append(el("div", {class: "card-foot"},
    el("span", {class: "muted small"}, watch ? "Bought it after checking a live quote? Log your actual fill:" : "After you place it in Fidelity:"),
    el("button", {type: "button", onclick: () => holder.replaceChildren(boughtForm(idea, holder))}, "I bought this")),
    holder);
  return card;
}

function glance(ideas) {
  const t = el("table", {class: "glance"});
  t.append(el("tr", {}, ["#", "Symbol", "Trade", "Expiration", "Strike(s)", "Call/Put", "Qty", "Limit", "Max loss", "Market", "Score"].map((h) => el("th", {}, h))));
  for (const i of ideas) {
    t.append(el("tr", {class: "clickable", title: "Go to this idea", onclick: () => {
      const c = $("idea-" + i.rank);
      if (c) c.scrollIntoView({behavior: "smooth", block: "start"});
    }},
      el("td", {}, i.rank), el("td", {}, el("b", {}, i.underlying)), el("td", {}, i.strategy_label || stratLabel(i.strategy)),
      el("td", {}, dayText(i.expiration)), el("td", {}, i.legs.map((l) => Number(l.strike).toFixed(2)).join(" / ")),
      el("td", {}, el("span", {class: "cp-mini " + i.side}, i.side.toUpperCase())),
      el("td", {class: "num"}, i.contracts), el("td", {class: "num"}, "$" + num(i.limit_price)),
      el("td", {class: "num"}, money(i.max_loss)),
      el("td", {}, el("span", {class: alignCls((i.market || {}).label)}, (i.market || {}).label || "-")),
      el("td", {class: "num"}, el("span", {class: "score-pill " + scoreClass(i.score)}, num(i.score, 0)))));
  }
  return el("div", {class: "table-wrap"}, t);
}

function renderIdeas(s) {
  const r = s.result;
  $("tab-ideas-n").textContent = r ? String(r.ideas.length) : "";
  $("ideas-title").textContent = s.mode === "watchlist" ? "Areas to look at (not tradable)" : `Ideas (up to ${s.rules.max_ideas})`;
  const key = JSON.stringify([r && (r.finished || r.started), s.scanning, s.synthetic]);
  if (key === sig.ideas || busy($("tab-ideas"))) return;
  sig.ideas = key;
  const box = $("ideas");
  box.replaceChildren();
  $("glance").replaceChildren();
  if (!r) { box.append(el("div", {class: "empty"}, s.scanning ? "Scanning..." : "No scan yet.")); return; }
  if (!r.ideas.length) {
    box.append(el("div", {class: "empty"}, "NO TRADE. Nothing passed every rule with fresh data. That is a valid answer; the list is never padded."));
    return;
  }
  r.ideas.forEach((i, k) => { i.rank = k + 1; });
  $("glance").append(glance(r.ideas));
  r.ideas.forEach((i) => box.append(ideaCard(i, s)));
}

// ---------- my trades ---------------------------------------------------------
function legsText(t) {
  const side = t.legs[0].side === "call" ? "Call" : "Put";
  return t.legs.map((l) => `${l.action === "BUY" ? "+" : "-"}${Number(l.strike).toFixed(2)}`).join(" / ") + " " + side + (t.legs.length > 1 ? "s" : "");
}
const STATUS_CLS = {TARGET: "st-target", STOP: "st-stop", "TIME EXIT": "st-time", "NOT MONITORED": "st-not", HOLD: "st-hold"};

function closeForm(t, row) {
  const credit = isCreditStrat(t.strategy);
  const f = el("form", {class: "inline-form"});
  const price = el("input", {type: "number", step: "0.01", min: "0", required: true, value: isNum(t.last_price) ? num(t.last_price) : ""});
  const qty = el("input", {type: "number", step: "1", min: "1", max: String(t.contracts), value: t.contracts});
  const day = el("input", {type: "date", value: todayISO()});
  const fees = el("input", {type: "number", step: "0.01", min: "0", value: "0"});
  f.append(el("label", {}, credit ? "Paid to close (per share; 0 if expired)" : "Sold at (per share; 0 if expired worthless)", price),
    el("label", {}, "Contracts", qty), el("label", {}, "Date", day), el("label", {}, "Fees ($)", fees),
    el("button", {type: "submit", class: "primary"}, "Record close"),
    el("button", {type: "button", class: "ghost", onclick: () => row.remove()}, "Cancel"));
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const r = await post("/api/trades/close", {id: t.id, exit_price: price.value, contracts: qty.value, closed_on: day.value, fees: fees.value});
    if (r.ok) { toast("Closed", `${t.underlying}: ${pnl(r.data.trade.pnl)} realized.`); row.remove(); sig.trades = null; poll(); }
    else toast("Not saved", r.data.error || ("HTTP " + r.status));
  });
  return f;
}

async function deleteTrade(t) {
  if (!confirm(`Delete this ${t.underlying} trade from your journal? This can't be undone. (It doesn't touch Fidelity.)`)) return;
  const r = await post("/api/trades/delete", {id: t.id});
  if (!r.ok) toast("Error", r.data.error || "failed");
  sig.trades = null;
  poll();
}

async function editNotes(t) {
  const v = prompt("Notes for this trade:", t.notes || "");
  if (v === null) return;
  const r = await post("/api/trades/notes", {id: t.id, notes: v});
  if (!r.ok) toast("Error", r.data.error || "failed");
  sig.trades = null;
  poll();
}

function notesCell(t) {
  return el("td", {class: "notes"}, t.notes || "", " ", el("button", {type: "button", class: "link", onclick: () => editNotes(t)}, t.notes ? "edit" : "add note"));
}

function renderTrades(s) {
  const trades = s.trades || [];
  const open = trades.filter((t) => !t.closed);
  const closed = trades.filter((t) => t.closed);
  $("tab-trades-n").textContent = open.length ? String(open.length) : "";
  if (activeTab !== "trades") return;
  const key = JSON.stringify([trades, s.journal, s.monitored]);
  if (key === sig.trades || busy($("open-trades")) || busy($("closed-trades"))) return;
  sig.trades = key;
  const j = s.journal || {};
  $("trade-stats").replaceChildren(
    tile("Open trades", String(j.open_count || 0), `${money(j.open_cost)} paid in premium`),
    tile("Open risk", money(j.open_risk), `of ${money(s.rules.max_total_open_risk)} cap | ${money(s.rules.max_risk_per_trade)} per trade`, j.open_risk > s.rules.max_total_open_risk ? "bad" : ""),
    tile("Unrealized P&L", el("span", {class: signCls(j.unrealized)}, j.unrealized === null || j.unrealized === undefined ? "-" : pnl(j.unrealized)),
      s.monitored ? `from fresh quotes (${j.unrealized_count || 0} of ${j.open_count || 0} trades)` : "not tracked in watchlist mode"),
    tile("Realized P&L", el("span", {class: signCls(j.realized)}, pnl(j.realized || 0)), `${j.closed_count || 0} closed, after fees`),
    tile("Win rate", isNum(j.win_rate) ? pct(j.win_rate, 0) : "-",
      j.closed_count ? `avg win ${money(j.avg_win)} | avg loss ${money(j.avg_loss)}` : "no closed trades yet"));
  const note = $("monitor-note");
  note.classList.toggle("hidden", !!s.monitored);
  note.textContent = s.monitored ? "" : "Watchlist mode: your trades are saved, but prices are delayed, so there are no live marks or exit alerts. Check positions in Fidelity.";

  const ot = $("open-trades");
  ot.replaceChildren(el("tr", {}, ["Opened", "Symbol", "Trade", "Expiration", "Strikes", "Qty", "Entry", "Max loss", "Now", "P&L", "Status", "Notes", ""].map((h) => el("th", {}, h))));
  if (!open.length) ot.append(el("tr", {}, el("td", {colspan: 13, class: "muted"}, "No open trades. Use \"I bought this\" on an idea, paste your orders, or add one below.")));
  for (const t of open) {
    const dl = daysLeft(t.expiration);
    const row = el("tr", {},
      el("td", {}, dayText(t.opened_on)), el("td", {}, el("b", {}, t.underlying)),
      el("td", {}, stratLabel(t.strategy)),
      el("td", {}, dayText(t.expiration), el("div", {class: "muted small" + (dl <= s.rules.time_exit_dte ? " warn-text" : "")}, dl < 0 ? "expired" : `${dl} days left`)),
      el("td", {}, legsText(t)), el("td", {class: "num"}, t.contracts),
      el("td", {class: "num"}, "$" + num(t.entry), el("div", {class: "muted small"}, isCreditStrat(t.strategy) ? "credit" : "debit")),
      el("td", {class: "num"}, t.max_loss === null ? "undefined" : money(t.max_loss)),
      el("td", {class: "num"}, isNum(t.last_price) && s.monitored ? "$" + num(t.last_price) : "-"),
      el("td", {class: "num " + signCls(t.unrealized)}, t.unrealized === null || !s.monitored ? "-" : pnl(t.unrealized)),
      el("td", {}, el("span", {class: "status " + (s.monitored ? (STATUS_CLS[t.status] || "") : "st-not")}, s.monitored ? (t.status || "-") : "not monitored"),
        t.status_detail && s.monitored ? el("div", {class: "muted small"}, t.status_detail) : null),
      notesCell(t),
      el("td", {class: "actions"}));
    row.lastChild.append(el("button", {type: "button", onclick: () => {
      if (row.nextSibling && row.nextSibling.classList && row.nextSibling.classList.contains("form-row")) return;
      const tr = el("tr", {class: "form-row"}, el("td", {colspan: 13}));
      tr.firstChild.append(closeForm(t, tr));
      row.after(tr);
    }}, "Close"), el("button", {type: "button", class: "ghost danger", onclick: () => deleteTrade(t)}, "Delete"));
    ot.append(row);
  }

  const ct = $("closed-trades");
  ct.replaceChildren(el("tr", {}, ["Opened", "Closed", "Symbol", "Trade", "Strikes", "Qty", "Entry", "Exit", "Fees", "P&L", "Return", "Notes", ""].map((h) => el("th", {}, h))));
  if (!closed.length) ct.append(el("tr", {}, el("td", {colspan: 13, class: "muted"}, "No closed trades yet.")));
  for (const t of closed) {
    const base = isCreditStrat(t.strategy) ? t.max_loss : t.entry * 100 * t.contracts;
    ct.append(el("tr", {},
      el("td", {}, dayText(t.opened_on)), el("td", {}, dayText(t.closed_on)), el("td", {}, el("b", {}, t.underlying)),
      el("td", {}, stratLabel(t.strategy)), el("td", {}, legsText(t)), el("td", {class: "num"}, t.contracts),
      el("td", {class: "num"}, "$" + num(t.entry)), el("td", {class: "num"}, isNum(t.exit_price) ? "$" + num(t.exit_price) : "-"),
      el("td", {class: "num"}, money(t.fees)),
      el("td", {class: "num " + signCls(t.pnl)}, pnl(t.pnl)),
      el("td", {class: "num " + signCls(t.pnl)}, isNum(t.pnl) && base ? spct(t.pnl / base, 0) : "-"),
      notesCell(t),
      el("td", {class: "actions"}, el("button", {type: "button", class: "ghost danger", onclick: () => deleteTrade(t)}, "Delete"))));
  }
}

// paste orders
async function runImport(commit) {
  const text = $("import-text").value;
  if (!text.trim()) { $("import-msg").textContent = "Paste some order text first."; return; }
  const r = await post("/api/trades/import", {text, commit});
  const ul = $("import-results");
  ul.replaceChildren();
  if (!r.ok) { $("import-msg").textContent = r.data.error || ("HTTP " + r.status); return; }
  $("import-msg").textContent = r.data.message || "";
  const LABEL = {open: "NEW TRADE", close: "CLOSES", skip: "SKIPPED", duplicate: "ALREADY SAVED"};
  for (const res of r.data.results) {
    ul.append(el("li", {class: "imp-" + res.status},
      el("span", {class: "imp-tag"}, LABEL[res.status] || res.status), " ", res.summary,
      res.warnings.length ? el("div", {class: "muted small"}, res.warnings.join("; ")) : null));
  }
  if (commit) {
    sig.trades = null;
    poll();
    if (r.data.results.every((x) => x.status !== "skip")) $("import-text").value = "";
  }
}
$("import-preview").addEventListener("click", () => runImport(false));
$("import-save").addEventListener("click", () => runImport(true));

// add a trade by hand
const addForm = $("add-form");
function syncAddForm() {
  const spread = addForm.kind.value === "spread";
  addForm.querySelector(".spread-only").classList.toggle("hidden", !spread);
  addForm.strike2.required = spread;
  const credit = addForm.action.value === "SELL";
  $("price-label").textContent = spread ? (credit ? "Net credit received (per share)" : "Net debit paid (per share)")
    : (credit ? "Premium received (per share)" : "Price per share (what you paid)");
}
addForm.kind.addEventListener("change", syncAddForm);
addForm.action.addEventListener("change", syncAddForm);
addForm.opened_on.value = todayISO();
syncAddForm();
addForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = addForm;
  const legs = [{action: f.action.value, side: f.side.value, strike: f.strike.value}];
  if (f.kind.value === "spread") legs.push({action: f.action.value === "BUY" ? "SELL" : "BUY", side: f.side.value, strike: f.strike2.value});
  const r = await post("/api/trades/add", {underlying: f.underlying.value, expiration: f.expiration.value, legs,
    contracts: f.contracts.value, price: f.price.value, opened_on: f.opened_on.value, fees: f.fees.value, notes: f.notes.value});
  if (r.ok) {
    $("add-msg").textContent = `Added: ${r.data.trade.underlying} ${stratLabel(r.data.trade.strategy)}.`;
    for (const n of ["underlying", "strike", "strike2", "price", "notes"]) f[n].value = "";
    sig.trades = null;
    poll();
  } else $("add-msg").textContent = r.data.error || ("HTTP " + r.status);
});

// ---------- scan details & alerts ---------------------------------------------
function renderDetails(s) {
  if (activeTab !== "details") return;
  const r = s.result;
  const key = JSON.stringify([r && (r.finished || r.started)]);
  if (key === sig.details) return;
  sig.details = key;
  $("status").textContent = `Data: ${s.provider}${s.synthetic ? " (SYNTHETIC)" : ""} | as of ${r && r.data_as_of ? when(r.data_as_of) : "-"} | ${r ? r.contracts_seen : 0} contracts examined`;
  const rej = $("rejections");
  rej.replaceChildren(el("tr", {}, el("th", {}, "Filter"), el("th", {}, "Contracts rejected")));
  if (r) {
    const entries = Object.entries(r.rejections);
    if (!entries.length) rej.append(el("tr", {}, el("td", {colspan: 2}, "none")));
    entries.forEach(([k, v]) => rej.append(el("tr", {}, el("td", {}, k), el("td", {class: "num"}, v))));
  }
  const sym = $("symbols");
  sym.replaceChildren(el("tr", {}, ["Symbol", "Price", "Day", "20d", "SMA20", "SMA50", "Realized vol", "ATM IV / RV", "Earnings / events", "Status"].map((h) => el("th", {}, h))));
  if (r) Object.values(r.symbols).forEach((i) => sym.append(el("tr", {},
    el("td", {}, el("b", {}, i.symbol)), el("td", {class: "num"}, num(i.price)),
    el("td", {class: "num " + signCls(i.chg1d)}, spct(i.chg1d)), el("td", {class: "num " + signCls(i.ret20)}, spct(i.ret20)),
    el("td", {class: "num"}, num(i.sma_fast)), el("td", {class: "num"}, num(i.sma_slow)), el("td", {class: "num"}, pct(i.realized_vol)),
    el("td", {class: "num"}, i.iv_rv ? num(i.iv_rv, 2) + "x" : "-"),
    el("td", {}, [i.earnings, i.event].filter(Boolean).join("; ") || "-"), el("td", {}, i.status || "-"))));
}

function renderAlerts(s) {
  const rec = (s.recent_alerts || []).slice().reverse();
  $("tab-alerts-n").textContent = rec.length ? String(rec.length) : "";
  if (activeTab !== "alerts") return;
  const key = JSON.stringify(rec.map((a) => a.id));
  if (key === sig.alerts) return;
  sig.alerts = key;
  const ul = $("alerts");
  ul.replaceChildren();
  if (!rec.length) ul.append(el("li", {class: "muted"}, "No alerts yet."));
  rec.forEach((a) => ul.append(el("li", {}, el("time", {}, when(a.time)), el("b", {}, a.title), " ", a.body)));
}

function render(s) {
  renderTop(s);
  renderMarket(s);
  renderIdeas(s);
  renderTrades(s);
  renderDetails(s);
  renderAlerts(s);
}

async function poll() {
  try {
    const r = await fetch("/api/state?after=" + (lastAlertId || 0), {credentials: "same-origin"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    state = await r.json();
    const fresh = state.alerts || [];
    if (lastAlertId === null) {
      lastAlertId = fresh.length ? fresh[fresh.length - 1].id : 0;   // don't replay old alerts on load
    } else {
      fresh.forEach(popup);
      if (fresh.length) lastAlertId = fresh[fresh.length - 1].id;
    }
    render(state);
  } catch (e) {
    $("scan-meta").textContent = "Cannot reach the local server: " + e.message;
  }
}

$("refresh-btn").addEventListener("click", async () => {
  const r = await post("/api/refresh", {});
  if (!r.ok) toast("Refresh", r.data.message || r.data.error || ("HTTP " + r.status));
  poll();
});

function updateNotifyButton() {
  const b = $("notify-btn");
  if (!("Notification" in window)) { b.textContent = "Pop-ups unsupported"; b.disabled = true; return; }
  if (Notification.permission === "granted") { b.textContent = "Pop-ups on"; b.disabled = true; }
  else if (Notification.permission === "denied") { b.textContent = "Pop-ups blocked in browser"; b.disabled = true; }
}
$("notify-btn").addEventListener("click", async () => {
  if (!("Notification" in window)) return;
  await Notification.requestPermission();
  updateNotifyButton();
});
updateNotifyButton();

// ---------- settings ----------------------------------------------------
let settingsFields = [];

function fieldValueText(f) {
  if (Array.isArray(f.value)) return f.value.join(", ");
  return String(f.value);
}

function settingsMsg(text, ok) {
  const m = $("settings-msg");
  m.className = "box " + (ok ? "ok" : "error");
  m.textContent = text;
}

function updateSummary() {
  const get = (name) => {
    const i = document.querySelector(`[data-name="${name}"]`);
    return i ? Number(i.value) : NaN;
  };
  const acct = get("account.account_size");
  const per = acct * get("account.max_risk_per_trade_pct") / 100;
  const tot = acct * get("account.max_total_open_risk_pct") / 100;
  const wkeys = ["trend", "vol_edge", "payoff", "liquidity", "days_to_expiry", "delta", "market_alignment"];
  const ws = wkeys.map((k) => get("scoring." + k));
  const wsum = ws.reduce((a, b) => a + (isFinite(b) ? b : 0), 0);
  const wtxt = wsum > 0 ? " Score weights as % of the score: " + wkeys.map((k, i) =>
    `${k.replace(/_/g, " ")} ${Math.round((isFinite(ws[i]) ? ws[i] : 0) / wsum * 100)}%`).join(", ") + "." : " Score weights: at least one must be above 0.";
  $("settings-summary").textContent = (isFinite(per) && isFinite(tot)
    ? `With these values: ${money(per)} max risk per trade, ${money(tot)} max total open risk.` : "") + wtxt;
}

function renderSettings(fields) {
  settingsFields = fields;
  const form = $("settings-form");
  form.replaceChildren();
  const groups = new Map();
  for (const f of fields) {
    if (!groups.has(f.section)) {
      const fs = el("fieldset", {}, el("legend", {}, f.section_title));
      groups.set(f.section, fs);
      form.append(fs);
    }
    const name = f.section + "." + f.key;
    const id = "set-" + name.replace(".", "-");
    let input;
    if (f.kind === "bool") {
      input = el("input", {type: "checkbox", id});
      input.checked = !!f.value;
    } else if (f.choices) {
      input = el("select", {id}, f.choices.map((c) => el("option", {value: c}, c)));
      input.value = f.value;
    } else if (f.kind === "int" || f.kind === "float") {
      input = el("input", {type: "number", id, step: f.kind === "int" ? "1" : "any", value: String(f.value)});
    } else {
      input = el("input", {type: "text", id, value: fieldValueText(f)});
    }
    input.dataset.name = name;
    input.dataset.kind = f.kind;
    input.dataset.orig = f.kind === "bool" ? String(!!f.value) : fieldValueText(f);
    input.addEventListener("input", () => {
      const now = input.type === "checkbox" ? String(input.checked) : input.value;
      input.classList.toggle("changed", now !== input.dataset.orig);
      updateSummary();
    });
    input.addEventListener("change", () => input.dispatchEvent(new Event("input")));
    const row = el("div", {class: "set-row" + (f.kind.startsWith("list") ? " wide-input" : "")},
      el("label", {for: id}, f.label), input, f.help ? el("div", {class: "help"}, f.help) : null);
    groups.get(f.section).append(row);
  }
  updateSummary();
}

async function openSettings() {
  $("settings").classList.remove("hidden");
  $("settings-msg").classList.add("hidden");
  const r = await fetch("/api/settings", {credentials: "same-origin"});
  if (!r.ok) { settingsMsg("Could not load settings (HTTP " + r.status + ").", false); return; }
  renderSettings((await r.json()).fields);
  $("settings").scrollIntoView({behavior: "smooth", block: "start"});
}

async function saveSettings(rescan) {
  const values = {};
  for (const input of document.querySelectorAll("#settings-form [data-name]")) {
    values[input.dataset.name] = input.type === "checkbox" ? input.checked : input.value;
  }
  const r = await post("/api/settings", {values, rescan});
  if (!r.ok) { settingsMsg(r.data.error || ("HTTP " + r.status), false); return; }
  renderSettings(r.data.fields);
  settingsMsg(r.data.message, true);
  poll();
}

$("settings-btn").addEventListener("click", () => {
  if ($("settings").classList.contains("hidden")) openSettings(); else $("settings").classList.add("hidden");
});
$("settings-close").addEventListener("click", () => $("settings").classList.add("hidden"));
$("settings-save").addEventListener("click", () => saveSettings(false));
$("settings-save-scan").addEventListener("click", () => saveSettings(true));

poll();
setInterval(poll, 5000);
