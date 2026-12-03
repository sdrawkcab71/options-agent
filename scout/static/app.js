"use strict";
// Options Scout front end. Plain JS, no external libraries. All data is inserted
// with textContent (never innerHTML) so nothing from the data feed can run as code.

const CSRF = document.querySelector('meta[name="csrf-token"]').content;
const MODE = document.querySelector('meta[name="scout-mode"]').content;
let lastAlertId = null;
let state = null;
let editing = false; // pause re-rendering cards while the user types in a form

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined) continue;
    n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return n;
}
const $ = (id) => document.getElementById(id);
const money = (x) => x === null || x === undefined ? "-" : "$" + Number(x).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
const num = (x, d = 2) => x === null || x === undefined ? "-" : Number(x).toFixed(d);
const pct = (x, d = 1) => x === null || x === undefined ? "-" : (Number(x) * 100).toFixed(d) + "%";
function when(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString("en-US", {timeZone: "America/New_York", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) + " ET";
}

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
  setTimeout(() => t.remove(), 9000);
}

function popup(a) {
  const prefix = state && state.synthetic ? "[SYNTHETIC] " : "";
  if ("Notification" in window && Notification.permission === "granted") {
    try { new Notification(prefix + a.title, {body: a.body + "\nNot financial advice.", tag: "scout-" + a.id}); } catch (e) { /* ignore */ }
  }
  toast(prefix + a.title, a.body);
}

// ---------- rendering -----------------------------------------------------
function renderBanners(s) {
  const pill = $("mode-pill");
  pill.textContent = s.mode.toUpperCase();
  pill.className = "pill " + s.mode;
  const b = $("mode-banner");
  if (s.mode === "demo") {
    b.className = "banner synthetic";
    b.textContent = "DEMO MODE: all prices, quotes and VIX values on this page are SYNTHETIC (made up). Do not trade from them.";
  } else if (s.mode === "watchlist") {
    b.className = "banner watchlist";
    b.textContent = "WATCHLIST MODE: delayed data (up to 4 days old). These are areas to look at, NOT tradable prices. No position logging or price alerts.";
  } else {
    b.className = "banner";
    b.textContent = "LIVE MODE: scans every 15 minutes during market hours (9:30-16:00 ET). Stale or missing data means no recommendation.";
  }
  $("positions-section").classList.toggle("hidden", s.mode === "watchlist");
  $("ideas-title").textContent = s.mode === "watchlist" ? "Areas to look at (not tradable)" : `Ideas (up to ${s.rules.max_ideas}, never padded)`;
}

function renderStatus(s) {
  const r = s.result;
  const st = $("status");
  st.replaceChildren();
  const item = (label, value) => st.append(el("div", {}, el("span", {}, label), value));
  item("Data:", s.provider + (s.synthetic ? " (SYNTHETIC)" : ""));
  item("Last scan:", r ? when(r.finished || r.started) : (s.scanning ? "running..." : "none yet"));
  item("Data as of:", r && r.data_as_of ? when(r.data_as_of) : "-");
  if (r && r.vix) item("VIX:", `${num(r.vix.value)} (${r.vix_regime || "unusable"}) - ${r.vix.source}, ${when(r.vix.as_of)}`);
  else item("VIX:", "none (no ideas without VIX)");
  if (r) {
    const st2 = r.stats;
    let credits = `${st2.credits} credits, ${st2.requests} requests` + (s.synthetic ? " (simulated)" : "");
    if (st2.credits_remaining !== null) credits += ` | ${st2.credits_remaining.toLocaleString()} of ${(st2.credits_limit || 0).toLocaleString()} left today`;
    item("This scan:", credits);
  }
  item("Risk limits:", `${money(s.rules.max_risk_per_trade)} per trade, ${money(s.rules.max_total_open_risk)} total open (logged: ${money(s.open_risk)})`);
  if (s.mode === "live") {
    item("Market:", s.market_open_now ? "open" : "closed");
    if (s.next_auto_scan_seconds !== null && s.market_open_now) item("Next auto scan:", Math.ceil(s.next_auto_scan_seconds / 60) + " min");
  }
  const btn = $("refresh-btn");
  btn.disabled = s.scanning || s.refresh_wait > 0;
  btn.textContent = s.scanning ? "Scanning..." : s.refresh_wait > 0 ? `Refresh (${Math.ceil(s.refresh_wait)}s)` : "Refresh";
}

function renderList(id, items) {
  const box = $(id);
  box.replaceChildren();
  box.classList.toggle("hidden", !items || !items.length);
  if (items && items.length) box.append(el("ul", {}, items.map((t) => el("li", {}, t))));
}

// ---------- order ticket: one box per field, in the order a broker ticket asks for them ----------
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function expiryText(iso) {
  const [y, m, d] = iso.split("-").map(Number);   // no Date(): avoids a time-zone day shift
  return `${MONTHS[m - 1]} ${String(d).padStart(2, "0")} ${y}`;
}
function copyable(text, what) {
  return {title: "Click to copy", onclick: () => {
    if (navigator.clipboard) navigator.clipboard.writeText(String(text)).then(() => toast("Copied " + what, String(text)));
  }};
}
function tField(label, value, cls, copyText) {
  const v = el("div", Object.assign({class: "tv " + (cls || "")}, copyText !== undefined ? copyable(copyText, label.toLowerCase()) : {}), value);
  return el("div", {class: "tf"}, el("div", {class: "tl"}, label), v);
}
function orderTicket(idea, s) {
  const watch = !idea.tradable;
  const isCredit = idea.strategy.endsWith("credit_spread");
  const isSpread = idea.strategy.includes("spread");
  const exp = expiryText(idea.expiration);
  const ticket = el("div", {class: "ticket" + (watch ? " watch" : "")});
  ticket.append(el("div", {class: "ticket-head"},
    el("b", {}, watch ? "Order ticket (reference only: delayed data, not a tradable price)" : "Order ticket"),
    el("span", {}, isSpread ? "Trade type: multi-leg option (2 legs, same expiration)" : "Trade type: single option"),
    el("span", {class: "hint"}, "Click any value to copy it")));
  const legRow = (l, n) => el("div", {class: "trow"},
    isSpread ? tField("Leg", String(n + 1), "small") : null,
    tField("Action", l.action === "BUY" ? "Buy To Open" : "Sell To Open", l.action === "BUY" ? "buy" : "sell"),
    tField("Quantity", String(idea.contracts), "big", idea.contracts),
    tField("Symbol", idea.underlying, "big", idea.underlying),
    tField("Expiration", exp, "big", exp),
    tField("Strike", Number(l.strike).toFixed(2), "big", Number(l.strike).toFixed(2)),
    tField("Call / Put", l.side === "call" ? "CALL" : "PUT", "cp " + l.side),
  );
  idea.legs.forEach((l, n) => ticket.append(legRow(l, n)));
  const limit = num(idea.limit_price);
  ticket.append(el("div", {class: "trow"},
    tField("Order type", isSpread ? (isCredit ? "Net Credit (limit)" : "Net Debit (limit)") : "Limit"),
    tField(watch ? "Limit price (reference)" : (isSpread ? (isCredit ? "Limit credit" : "Limit debit") : "Limit price"),
      "$" + limit, "big price", limit),
    idea.max_entry !== null && idea.max_entry !== undefined && !isCredit
      ? tField("Don't pay above", "$" + num(idea.max_entry), "") : null,
    tField("Time in force", "Day"),
    tField("Est. cost / max loss", money(idea.max_loss), "loss"),
  ));
  return ticket;
}

function ideaCard(idea, s) {
  const synthetic = s.synthetic;
  const watch = !idea.tradable;
  const label = idea.strategy_label || idea.strategy.replace(/_/g, " ");
  const title = `#${idea.rank} ${idea.underlying}: ${label}, ${idea.expiration} (${idea.dte} days)`;
  const single = idea.asset_type === "Single stock";
  const unverified = (idea.earnings || "").startsWith("NOT VERIFIED");
  const legs = idea.legs.map((l) => `${l.action} ${l.symbol}`).join(" / ");
  const card = el("div", {class: "card" + (synthetic ? " synthetic" : "") + (watch ? " watch" : "")},
    el("div", {class: "card-head"},
      el("h3", {}, title,
        synthetic ? el("span", {class: "tag synth"}, "SYNTHETIC") : null,
        watch ? el("span", {class: "tag"}, "DELAYED - NOT TRADABLE") : null,
        idea.asset_type ? el("span", {class: "tag" + (single ? " warn" : "")}, single ? "Single stock: check Deloitte restricted list" : "ETF") : null,
        unverified ? el("span", {class: "tag nfa"}, "Earnings date not verified") : null,
        el("span", {class: "tag nfa"}, "Not financial advice")),
      el("div", {class: "score", title: "0-100, heuristic; untested"}, "Score " + num(idea.score, 1))),
    orderTicket(idea, s),
    el("div", {class: "order"},
      el("code", {}, idea.order_text),
      idea.tradable ? el("button", {type: "button", onclick: () => {
        navigator.clipboard && navigator.clipboard.writeText(idea.order_text).then(() => toast("Copied", "Order text copied. Enter it yourself in Fidelity."));
      }}, "Copy text") : null),
  );
  const isCredit = idea.strategy.endsWith("credit_spread");
  const isSpread = idea.strategy.includes("spread");
  const grid = el("div", {class: "grid"});
  const cell = (label, value, cls) => grid.append(el("div", {class: cls || ""}, el("span", {}, label), value));
  cell(isCredit ? "Limit credit" : (watch ? "Reference mid (delayed)" : (isSpread ? "Limit debit" : "Limit price")), money(idea.limit_price));
  if (idea.max_entry !== null && idea.max_entry !== undefined && !isCredit) cell(watch ? "Max entry (reference)" : "Don't pay above", money(idea.max_entry));
  cell(watch ? "Contracts (reference)" : "Contracts", idea.contracts);
  cell("Max loss", money(idea.max_loss), "loss");
  cell("Max profit", idea.max_profit === null || idea.max_profit === undefined ? "open-ended" : money(idea.max_profit));
  if (idea.reward_risk !== null && idea.reward_risk !== undefined) cell("Reward / risk", num(idea.reward_risk, 1) + "x");
  if (idea.breakeven !== null && idea.breakeven !== undefined) cell("Breakeven at expiry", num(idea.breakeven) + (idea.underlying_price ? ` (${((idea.breakeven / idea.underlying_price - 1) * 100).toFixed(1)}%)` : ""));
  if (idea.expected_move) cell("Expected move to expiry", "+/-" + num(idea.expected_move) + " (1 s.d.)");
  cell("Underlying", num(idea.underlying_price));
  if (idea.earnings) cell("Earnings", idea.earnings);
  cell(isSpread ? "Target (spread value)" : "Target (+" + s.rules.target_pct + "%)", money(idea.target_price));
  cell(isSpread ? "Stop (spread value)" : "Stop (-" + s.rules.stop_pct + "%)", money(idea.stop_price));
  cell("Time exit by", idea.time_exit_date);
  cell("Days to expiry", idea.dte);
  cell(isCredit ? "Short delta" : (isSpread ? "Bought leg delta" : "Delta"), num(idea.delta, 2));
  cell("IV / realized", idea.iv_to_realized === null ? "n/a" : num(idea.iv_to_realized, 2) + "x");
  cell("Bid/ask spread", num(idea.spread_pct, 1) + "% of mid");
  cell("Open int. / volume", `${(idea.open_interest || 0).toLocaleString()} / ${(idea.volume || 0).toLocaleString()}`);
  cell("Quote time", when(idea.quote_time));
  cell("Option symbols", legs, "wide");
  card.append(grid);
  card.append(el("h4", {}, "Thesis"), el("ul", {class: "why"}, idea.why.map((w) => el("li", {}, w))));
  if (idea.timing && idea.timing.length) card.append(el("h4", {}, "Timing & exits"), el("ul", {class: "why"}, idea.timing.map((w) => el("li", {}, w))));

  if (idea.tradable && s.positions !== null) {
    const fill = el("input", {type: "number", step: "0.01", min: "0.01", value: num(idea.limit_price), "aria-label": "Fill price",
      onfocus: () => { editing = true; }, onblur: () => { editing = false; }});
    const qty = el("input", {type: "number", step: "1", min: "1", value: idea.contracts, "aria-label": "Contracts",
      onfocus: () => { editing = true; }, onblur: () => { editing = false; }});
    const btn = el("button", {type: "button", onclick: async () => {
      btn.disabled = true;
      const r = await post("/api/positions", {idea_key: idea.key, fill_price: fill.value, contracts: qty.value});
      btn.disabled = false;
      editing = false;
      if (r.ok) toast("Logged", "Position logged. Exit alerts will follow while quotes are fresh."); else toast("Not logged", r.data.error || ("HTTP " + r.status));
      poll();
    }}, "I entered this");
    card.append(el("div", {class: "entered"},
      el("span", {}, "After you place it in Fidelity, log your actual fill:"),
      el("label", {}, (isCredit ? "credit " : "fill "), fill), el("label", {}, "contracts ", qty), btn));
  }
  return card;
}

function renderIdeas(s) {
  if (editing) return;
  const box = $("ideas");
  box.replaceChildren();
  const r = s.result;
  if (!r) { box.append(el("div", {class: "empty"}, s.scanning ? "Scanning..." : "No scan yet.")); return; }
  if (!r.ideas.length) {
    box.append(el("div", {class: "empty"}, "NO TRADE. No idea passed every rule with fresh data. The list is never padded."));
    return;
  }
  r.ideas.forEach((i, n) => { i.rank = n + 1; box.append(ideaCard(i, s)); });
}

function renderTables(s) {
  const r = s.result;
  const rej = $("rejections");
  rej.replaceChildren(el("tr", {}, el("th", {}, "Filter"), el("th", {}, "Contracts rejected")));
  if (r) {
    const entries = Object.entries(r.rejections);
    if (!entries.length) rej.append(el("tr", {}, el("td", {colspan: 2}, "none")));
    entries.forEach(([k, v]) => rej.append(el("tr", {}, el("td", {}, k), el("td", {class: "num"}, v))));
    rej.append(el("tr", {}, el("th", {}, "Contracts examined"), el("th", {class: "num"}, r.contracts_seen)));
  }
  const sym = $("symbols");
  sym.replaceChildren(el("tr", {}, ["Symbol", "Price", "20d", "SMA20", "SMA50", "Realized vol", "ATM IV / RV", "Earnings / events", "Status"].map((h) => el("th", {}, h))));
  if (r) Object.values(r.symbols).forEach((i) => sym.append(el("tr", {},
    el("td", {}, i.symbol), el("td", {class: "num"}, num(i.price)), el("td", {class: "num"}, i.ret20 === undefined || i.ret20 === null ? "-" : pct(i.ret20)),
    el("td", {class: "num"}, num(i.sma_fast)), el("td", {class: "num"}, num(i.sma_slow)), el("td", {class: "num"}, pct(i.realized_vol)),
    el("td", {class: "num"}, i.iv_rv ? num(i.iv_rv, 2) + "x" : "-"),
    el("td", {}, [i.earnings, i.event].filter(Boolean).join("; ") || "-"), el("td", {}, i.status || "-"))));

  if (s.positions !== null) {
    const pt = $("positions");
    pt.replaceChildren(el("tr", {}, ["Opened", "Position", "Entry", "Qty", "Max loss", "Now", "Status", "", ""].map((h) => el("th", {}, h))));
    const open = s.positions.filter((p) => !p.closed);
    if (!open.length) pt.append(el("tr", {}, el("td", {colspan: 9}, "No logged trades. Use \"I entered this\" on an idea after you place it in Fidelity.")));
    open.forEach((p) => {
      const cls = "st-" + String(p.status).split(" ")[0];
      pt.append(el("tr", {},
        el("td", {}, when(p.opened_at)),
        el("td", {}, `${p.underlying} ${p.strategy.replace(/_/g, " ")} ${p.expiration} ` + p.legs.map((l) => l.strike).join("/")),
        el("td", {class: "num"}, num(p.entry)), el("td", {class: "num"}, p.contracts),
        el("td", {class: "num"}, money(p.max_loss)), el("td", {class: "num"}, num(p.last_price)),
        el("td", {class: cls}, p.status), el("td", {}, p.status_detail || ""),
        el("td", {}, el("button", {type: "button", onclick: async () => {
          if (!confirm("Mark this logged trade as closed? (This only updates the log; close it yourself in Fidelity.)")) return;
          const r = await post("/api/positions/close", {id: p.id});
          if (!r.ok) toast("Error", r.data.error || "failed");
          poll();
        }}, "Mark closed"))));
    });
  }

  const ul = $("alerts");
  ul.replaceChildren();
  const rec = (s.recent_alerts || []).slice().reverse();
  if (!rec.length) ul.append(el("li", {}, "No alerts yet."));
  rec.forEach((a) => ul.append(el("li", {}, el("time", {}, when(a.time)), el("b", {}, a.title), " - ", a.body)));
}

function render(s) {
  renderBanners(s);
  renderStatus(s);
  const r = s.result;
  renderList("errors", r ? r.errors : []);
  renderList("notes", r ? r.notes : []);
  renderIdeas(s);
  renderTables(s);
}

async function poll() {
  try {
    const r = await fetch("/api/state?after=" + (lastAlertId || 0), {credentials: "same-origin"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    state = await r.json();
    const fresh = state.alerts || [];
    if (lastAlertId === null) {
      lastAlertId = fresh.length ? fresh[fresh.length - 1].id : 0;
      // first load: show the newest few as toasts only
      fresh.slice(-3).forEach((a) => toast((state.synthetic ? "[SYNTHETIC] " : "") + a.title, a.body));
    } else {
      fresh.forEach(popup);
      if (fresh.length) lastAlertId = fresh[fresh.length - 1].id;
    }
    render(state);
  } catch (e) {
    $("status").replaceChildren(el("div", {}, "Cannot reach the local server: " + e.message));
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
  $("settings-summary").textContent = isFinite(per) && isFinite(tot)
    ? `With these values: ${money(per)} max risk per trade, ${money(tot)} max total open risk.`
    : "";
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
