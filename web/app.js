// Mad Purjo web app. Plain ES modules, no build step, so it can be served
// from GitHub Pages as-is. Data lives in Supabase (row level security keeps
// each user to their own rows); backtests and daily recommendations are
// written by the scheduled jobs in engine/jobs.py.
import { createClient } from "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.45.4/+esm";

const cfg = window.MAD_PURJO_CONFIG || {};
const app = document.getElementById("app");
const tabbar = document.getElementById("tabbar");

if (!cfg.supabaseUrl || !cfg.supabaseAnonKey) {
  app.innerHTML = `<div class="card"><h1>Almost there</h1><p>This copy of the app has no Supabase settings yet.
  Copy <code>web/config.example.js</code> to <code>web/config.js</code> and fill it in, or set the
  <code>SUPABASE_URL</code> and <code>SUPABASE_ANON_KEY</code> repository variables so the Pages workflow writes it.</p></div>`;
  throw new Error("Missing config.js");
}

// Keep people signed in: the session (with its long-lived refresh token) is
// saved in localStorage and refreshed in the background, so a sign-in lasts
// until "Sign out". Asking for persistent storage stops the browser from
// clearing it when space runs low.
const sb = createClient(cfg.supabaseUrl, cfg.supabaseAnonKey, {
  auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true, storage: window.localStorage },
});
function keepStorage() {
  navigator.storage?.persist?.().catch(() => {});
}

// Pages opened inside another app (mail, chat or social apps) use a throwaway
// browser that forgets the sign-in when it closes.
const isStandalone = window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent);

// --------------------------------------------------------------------------
// Small helpers
// --------------------------------------------------------------------------

const RAW = Symbol("raw");
const raw = (s) => ({ [RAW]: String(s) });
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
/** Tagged template that escapes every value unless wrapped in raw() or an array of html results. */
function html(strings, ...values) {
  let out = "";
  strings.forEach((s, i) => {
    out += s;
    if (i < values.length) {
      const v = values[i];
      if (v && v[RAW] !== undefined) out += v[RAW];
      else if (Array.isArray(v)) out += v.map((x) => (x && x[RAW] !== undefined ? x[RAW] : esc(x))).join("");
      else if (v === false || v === null || v === undefined) out += "";
      else out += esc(v);
    }
  });
  return raw(out);
}
const render = (view) => { app.innerHTML = view[RAW]; window.scrollTo(0, 0); };

const MARKETS = {
  us: { label: "US stocks", short: "US", currency: "USD" },
  se: { label: "Swedish stocks", short: "SE", currency: "SEK" },
  crypto: { label: "Crypto", short: "Crypto", currency: "USD" },
};
const locale = navigator.language || "en-US";
const pct = (x, digits = 1) => (x === null || x === undefined || Number.isNaN(x) ? "–" : `${(x * 100).toFixed(digits)}%`);
const signedPct = (x, digits = 1) => (x === null || x === undefined ? "–" : `${x >= 0 ? "+" : ""}${(x * 100).toFixed(digits)}%`);
const num = (x, digits = 2) => (x === null || x === undefined ? "–" : Number(x).toLocaleString(locale, { maximumFractionDigits: digits }));
const money = (x, ccy, digits = 0) => (x === null || x === undefined ? "–"
  : Number(x).toLocaleString(locale, { style: "currency", currency: ccy, maximumFractionDigits: digits, minimumFractionDigits: digits }));
const tone = (x) => (x === null || x === undefined ? "" : x >= 0 ? "good" : "bad");
const fmtDate = (d) => (d ? new Date(d.length === 10 ? `${d}T12:00:00` : d).toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" }) : "–");
const shortDate = (d) => (d ? new Date(`${d}T12:00:00`).toLocaleDateString(locale, { day: "numeric", month: "short" }) : "–");
const displayTicker = (t) => String(t).replace(/\.ST$/, "");

let toastTimer;
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 4200);
}

async function callFunction(name, body) {
  const { data, error } = await sb.functions.invoke(name, { body });
  if (error) {
    let message = error.message;
    try {
      const payload = await error.context.json();
      if (payload?.error) message = payload.error;
    } catch { /* keep the generic message */ }
    throw new Error(message);
  }
  return data;
}

function check(result) {
  if (result.error) throw new Error(result.error.message);
  return result.data;
}

let pollTimer = null;
function stopPolling() { clearTimeout(pollTimer); pollTimer = null; }

// --------------------------------------------------------------------------
// Router
// --------------------------------------------------------------------------

let session = null;

const routes = [
  [/^#?\/?$/, "strategies", viewStrategies],
  [/^#\/new$/, "strategies", viewNewStrategy],
  [/^#\/new\/write$/, "strategies", viewFreeformStrategy],
  [/^#\/s\/([\w-]+)$/, "strategies", viewStrategy],
  [/^#\/today$/, "today", viewToday],
  [/^#\/paper$/, "paper", viewPaper],
  [/^#\/paper\/new(?:\?strategy=([\w-]+))?$/, "paper", viewNewPortfolio],
  [/^#\/p\/([\w-]+)$/, "paper", viewPortfolio],
  [/^#\/account$/, "account", viewAccount],
];

async function route() {
  stopPolling();
  if (!session) {
    tabbar.hidden = true;
    return viewLogin();
  }
  tabbar.hidden = false;
  const hash = location.hash || "#/";
  for (const [re, tab, view] of routes) {
    const m = hash.match(re);
    if (m) {
      tabbar.querySelectorAll("a").forEach((a) => a.classList.toggle("active", a.dataset.tab === tab));
      try {
        await view(...m.slice(1));
      } catch (err) {
        console.error(err);
        render(html`<div class="notice error">${err.message || "Something went wrong."}</div>
          <button class="btn" onclick="location.reload()">Reload</button>`);
      }
      return;
    }
  }
  location.hash = "#/";
}

window.addEventListener("hashchange", route);
sb.auth.onAuthStateChange((_event, s) => {
  const changed = !!s !== !!session;
  session = s;
  if (s) keepStorage();
  if (changed) route();
});
sb.auth.getSession().then(({ data }) => { session = data.session; route(); });

// --------------------------------------------------------------------------
// Login
// --------------------------------------------------------------------------

function viewLogin(mode = "signin") {
  const signup = mode === "signup";
  render(html`
    <div class="card" style="margin-top:24px">
      <h1>${signup ? "Create your account" : "Sign in"}</h1>
      <p class="muted small">Build investment strategies in plain words, backtest them, and paper trade them.</p>
      <form id="login">
        <label for="email">Email</label>
        <input id="email" type="email" autocomplete="email" required>
        <label for="password">Password</label>
        <input id="password" type="password" autocomplete="${signup ? "new-password" : "current-password"}" minlength="8" required>
        <button class="btn primary block" type="submit">${signup ? "Create account" : "Sign in"}</button>
      </form>
      <div class="btn-row" style="justify-content:space-between">
        <button class="link-btn" id="magic">Email me a sign-in link</button>
        <button class="link-btn" id="switch">${signup ? "I have an account" : "Create an account"}</button>
      </div>
      ${isIOS && !isStandalone ? html`<p class="hint">To stay signed in, open this page in Safari, tap Share, then
        "Add to Home Screen", and start the app from that icon. Pages opened from inside other apps forget the sign-in.</p>` : html``}
    </div>`);
  document.getElementById("switch").onclick = () => viewLogin(signup ? "signin" : "signup");
  const redirect = location.origin + location.pathname;
  document.getElementById("magic").onclick = async () => {
    const email = document.getElementById("email").value.trim();
    if (!email) return toast("Enter your email first.");
    const { error } = await sb.auth.signInWithOtp({ email, options: { emailRedirectTo: redirect } });
    toast(error ? error.message : "Check your email for the sign-in link.");
  };
  document.getElementById("login").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    const { data, error } = signup
      ? await sb.auth.signUp({ email, password, options: { emailRedirectTo: redirect } })
      : await sb.auth.signInWithPassword({ email, password });
    btn.disabled = false;
    if (error) return toast(error.message);
    if (signup && !data.session) toast("Check your email to confirm your account, then sign in.");
  };
}

// --------------------------------------------------------------------------
// Strategies
// --------------------------------------------------------------------------

function statusPill(s) {
  if (s.status === "pending") return html`<span class="pill pending">Backtesting…</span>`;
  if (s.status === "error") return html`<span class="pill error">Problem</span>`;
  const rec = s.recommendation;
  if (!rec) return html``;
  const label = { trade: "Trade today", rebalance: "Rebalance", hold: "Hold", cash: "In cash" }[rec.action] || rec.action;
  return html`<span class="pill ${rec.action}">${label}</span>`;
}

/** Two big numbers for list cards. */
function quickStats(m) {
  if (!m) return html``;
  return html`<div class="stats">
    <div class="stat"><div class="label">Per year</div><div class="value ${tone(m.annual_return)}">${signedPct(m.annual_return)}</div></div>
    <div class="stat"><div class="label">Worst drop</div><div class="value bad">${pct(m.max_drawdown)}</div></div>
  </div>`;
}

function metricStats(m, bm) {
  if (!m) return html``;
  const vs = (k) => (bm && bm[k] !== null && bm[k] !== undefined ? html`<div class="sub">Benchmark ${pct(bm[k])}</div>` : html``);
  return html`<div class="stats">
    <div class="stat"><div class="label">Per year</div><div class="value ${tone(m.annual_return)}">${signedPct(m.annual_return)}</div>${vs("annual_return")}</div>
    <div class="stat"><div class="label">Worst drop</div><div class="value bad">${pct(m.max_drawdown)}</div>${vs("max_drawdown")}</div>
  </div>`;
}

async function viewStrategies() {
  const strategies = check(await sb.from("strategies")
    .select("id,name,market,summary,status,error,backtest->metrics,backtest->benchmark_metrics,recommendation,is_favorite,created_at")
    .order("is_favorite", { ascending: false }).order("created_at", { ascending: false }));
  render(html`
    <h1>Strategies</h1>
    ${strategies.length ? html`<a class="btn primary block" style="margin:4px 0 8px" href="#/new">+ New strategy</a>` : html``}
    ${strategies.length === 0 ? html`
      <div class="card">
        <h3>Start with an idea</h3>
        <p class="muted">Describe a strategy in plain words, like “Buy the 3 Swedish large caps with the best 6-month momentum, rebalance monthly”. Claude turns it into exact rules and it gets backtested automatically.</p>
        <a class="btn primary block" href="#/new">Create your first strategy</a>
      </div>` : html``}
    ${strategies.map((s) => html`
      <a class="card" href="#/s/${s.id}">
        <div class="card-row">
          <div>
            <h3>${s.is_favorite ? "★ " : ""}${s.name}</h3>
            <div class="muted small">${MARKETS[s.market]?.label || s.market}</div>
          </div>
          ${statusPill(s)}
        </div>
        ${s.status === "error" ? html`<div class="notice error small">${s.error}</div>` : quickStats(s.metrics)}
      </a>`)}
  `);
}

const EXAMPLES = {
  us: [
    "Hold the 3 strongest of SPY, QQQ, IWM, EFA, TLT and GLD by 6-month return. Rebalance monthly. Go to cash when SPY is below its 200-day average.",
    "Buy the Magnificent 7 stocks with equal weight and rebalance every quarter.",
    "Buy AAPL, MSFT and NVDA when RSI(14) drops below 30 and sell when it goes above 70.",
  ],
  se: [
    "Hold the 5 OMXS30 stocks with the best 12-month momentum, equal weight, rebalance monthly.",
    "Invest in Investor B, Volvo B, Atlas Copco A and Assa Abloy B, but only while each is above its 200-day average. Check weekly.",
    "Swedish banks (SEB, SHB, Swedbank, Nordea): weight by low volatility and rebalance quarterly.",
  ],
  crypto: [
    "60% BTC and 40% ETH, rebalanced monthly.",
    "Hold the top 3 of BTC, ETH, SOL, XRP, ADA, AVAX and LINK by 30-day return, but only when BTC is above its 100-day average. Check weekly.",
    "Buy BTC when its 50-day average crosses above the 200-day average and sell when it crosses below.",
  ],
};

// Guided "new strategy" flow ------------------------------------------------
// A few simple questions, each with a tip, that build a plain-language
// description. Claude then turns the description into exact rules, the same as
// when the user writes it themselves.

const UNIVERSE_TEXT = {
  us: "from the S&P 100 stocks",
  se: "from the Stockholm Large Cap stocks",
  crypto: "from the 20 largest coins",
};
const MARKET_INFO = {
  us: "Apple, Microsoft, Nvidia, index funds like SPY. Prices in USD.",
  se: "Volvo, Ericsson, Investor, the big banks. Prices in SEK.",
  crypto: "Bitcoin, Ethereum and other large coins. Trades every day.",
};
const PICKS = {
  largest: { label: "The biggest companies", info: "Rank by market cap and hold the largest.", crypto: "The biggest coins",
    text: (n, m) => `Hold the ${n} largest ${m === "crypto" ? "coins" : "companies"} by market cap ${UNIVERSE_TEXT[m]}.` },
  momentum: { label: "The strongest recent risers", info: "Momentum: hold what has gone up the most lately.",
    text: (n, m) => `Hold the ${n} ${m === "crypto" ? "coins" : "stocks"} ${UNIVERSE_TEXT[m]} with the best return over the last 6 months.` },
  calm: { label: "The calmest ones", info: "Low volatility: hold what moves the least.",
    text: (n, m) => `Hold the ${n} ${m === "crypto" ? "coins" : "stocks"} ${UNIVERSE_TEXT[m]} with the lowest volatility over the last 6 months.` },
  own: { label: "My own picks", info: "Name the stocks or coins yourself.",
    text: (n, m, own) => `Hold ${own || "my chosen assets"}.` },
};
const PROTECT = {
  none: { label: "Always stay invested", info: "Simple. You ride out every drop.", text: () => "" },
  market: { label: "Go to cash when the market falls", info: "Sell everything when the index is below its 200-day average.",
    text: (m) => `Go to cash when ${{ us: "SPY", se: "the OMXS30 index", crypto: "BTC" }[m]} is below its 200-day average.` },
  each: { label: "Sell a holding when its trend turns down", info: "Each one is sold when it falls below its 200-day average.",
    text: () => "Only hold an asset while its price is above its 200-day average." },
  stop: { label: "Sell after a big drop", info: "Sell a holding that falls 15% from its recent high.",
    text: () => "Sell a holding when it is down 15% or more from its highest price in the last 3 months." },
};
const FREQ = { weekly: "every week", monthly: "every month", quarterly: "every quarter" };
const WEIGHT = { equal: "Equal parts", calm: "More in the calmer ones" };

let guide = null;
function newGuide() {
  return { step: 0, market: localStorage.getItem("mp.market") || "se", pick: null, n: 5, own: "",
    protect: null, freq: "monthly", weight: "equal", extra: "" };
}

function guideText(g) {
  const parts = [PICKS[g.pick].text(g.n, g.market, g.own.trim()), PROTECT[g.protect].text(g.market),
    `Rebalance ${FREQ[g.freq]}${g.weight === "calm" ? ", giving more weight to the calmer assets" : " in equal parts"}.`];
  if (g.extra.trim()) parts.push(g.extra.trim());
  return parts.filter(Boolean).join(" ");
}

function optionList(name, options, current, extra = () => html``) {
  return html`<div class="options">${Object.entries(options).map(([k, o]) => html`
    <button type="button" class="option ${k === current ? "on" : ""}" data-${name}="${k}">
      <span class="o-title">${typeof o === "string" ? o : o.label}</span>
      ${o.info ? html`<span class="o-info">${o.info}</span>` : html``}${extra(k)}
    </button>`)}</div>`;
}

function viewNewStrategy() {
  if (!guide || guide.done) guide = newGuide();
  const g = guide;
  const steps = ["Market", "What to buy", "Protection", "How often", "Check and create"];
  const tip = (t) => html`<div class="tip"><b>Tip</b> ${t}</div>`;
  const nav = (canNext, nextLabel = "Next") => html`
    <div class="guide-nav">
      ${g.step > 0 ? html`<button type="button" class="btn" id="g-back">Back</button>` : html`<a class="btn" href="#/">Cancel</a>`}
      <button type="button" class="btn primary" id="g-next" ${canNext ? raw("") : raw("disabled")}>${nextLabel}</button>
    </div>`;
  let body;
  if (g.step === 0) {
    body = html`
      <h2 class="q">Which market do you want to invest in?</h2>
      ${optionList("market", Object.fromEntries(Object.entries(MARKETS).map(([k, m]) => [k, { label: m.label, info: MARKET_INFO[k] }])), g.market)}
      ${tip("Start with the market you know best. You can make more strategies later for the others.")}
      ${nav(!!g.market)}`;
  } else if (g.step === 1) {
    const picks = Object.fromEntries(Object.entries(PICKS).map(([k, p]) => [k, { ...p, label: g.market === "crypto" && p.crypto ? p.crypto : p.label }]));
    body = html`
      <h2 class="q">What should the strategy buy?</h2>
      ${optionList("pick", picks, g.pick)}
      ${g.pick && g.pick !== "own" ? html`
        <label for="g-n">How many to hold at a time?</label>
        <input id="g-n" type="number" inputmode="numeric" min="1" max="30" value="${g.n}">` : html``}
      ${g.pick === "own" ? html`
        <label for="g-own">Which ones?</label>
        <input id="g-own" type="text" placeholder="${{ us: "e.g. Apple, Microsoft, Nvidia", se: "e.g. Volvo B, Investor B, Atlas Copco A", crypto: "e.g. Bitcoin and Ethereum" }[g.market]}" value="${g.own}">` : html``}
      ${tip("Holding 5 to 10 assets spreads the risk. With just 1 or 2, a single bad company can hurt a lot.")}
      ${nav(!!g.pick && (g.pick !== "own" || g.own.trim().length > 1))}`;
  } else if (g.step === 2) {
    body = html`
      <h2 class="q">How should it protect you in a crash?</h2>
      ${optionList("protect", PROTECT, g.protect)}
      ${tip("Rules like these often cut big losses, like 2008 or 2020, but they can also sell too late and buy back too late. The backtest shows you the trade-off.")}
      ${nav(!!g.protect)}`;
  } else if (g.step === 3) {
    body = html`
      <h2 class="q">How often should it check and trade?</h2>
      ${optionList("freq", { weekly: { label: "Every week", info: "Reacts faster, trades more." }, monthly: { label: "Every month", info: "A good default for most strategies." }, quarterly: { label: "Every quarter", info: "Very few trades and low fees." } }, g.freq)}
      <h2 class="q" style="margin-top:24px">How should the money be split?</h2>
      ${optionList("weight", { equal: { label: WEIGHT.equal, info: "The same amount in each holding." }, calm: { label: WEIGHT.calm, info: "Less money in the ones that swing a lot." } }, g.weight)}
      ${tip("Checking less often means fewer trades, so less goes to fees and taxes.")}
      ${nav(true)}`;
  } else {
    body = html`
      <h2 class="q">Here's your strategy</h2>
      <p class="muted">Claude turns this into exact rules. You can edit the text first.</p>
      <textarea id="g-text" maxlength="4000" style="min-height:190px">${guideText(g)}</textarea>
      ${tip("After it's created you'll see a 5-year backtest. If you don't like the result, use \"Change it\" on the strategy page to adjust it in plain words.")}
      ${nav(true, "Create strategy")}`;
  }
  render(html`
    <a href="#/" class="back">‹ Strategies</a>
    <h1>New strategy</h1>
    <div class="progress" aria-label="Step ${g.step + 1} of ${steps.length}">${steps.map((_, i) => html`<span class="${i <= g.step ? "on" : ""}"></span>`)}</div>
    <div class="muted small">Step ${g.step + 1} of ${steps.length} · ${steps[g.step]}</div>
    ${body}
    <p class="center small" style="padding:18px 0 0"><a href="#/new/write">Rather write it in your own words?</a></p>`);

  const redraw = () => { const y = window.scrollY; viewNewStrategy(); window.scrollTo(0, y); };
  document.querySelectorAll(".option").forEach((b) => (b.onclick = () => {
    for (const key of ["market", "pick", "protect", "freq", "weight"]) {
      if (b.dataset[key]) {
        g[key] = b.dataset[key];
        if (key === "market") localStorage.setItem("mp.market", g.market);
      }
    }
    redraw();
  }));
  const n = document.getElementById("g-n");
  if (n) n.oninput = () => { g.n = Math.max(1, Math.min(30, Math.round(Number(n.value) || 1))); };
  const own = document.getElementById("g-own");
  if (own) own.oninput = () => {
    g.own = own.value;
    document.getElementById("g-next").disabled = own.value.trim().length < 2;
  };
  document.getElementById("g-back")?.addEventListener("click", () => { g.step -= 1; viewNewStrategy(); });
  document.getElementById("g-next").onclick = async (e) => {
    if (g.step < steps.length - 1) { g.step += 1; return viewNewStrategy(); }
    const btn = e.currentTarget;
    const prompt = document.getElementById("g-text").value.trim();
    if (prompt.length < 5) return toast("The description is empty.");
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Claude is designing it…';
    try {
      const res = await callFunction("generate-strategy", { prompt, market: g.market });
      g.done = true;
      location.hash = `#/s/${res.strategy.id}`;
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = "Create strategy";
    }
  };
}

function viewFreeformStrategy() {
  let market = localStorage.getItem("mp.market") || "us";
  const draw = () => {
    render(html`
      <a href="#/new" class="back">‹ Guided setup</a>
      <h1>Write your strategy</h1>
      <p class="lead">Describe it in your own words, in English or Swedish. Claude turns it into exact rules and it gets backtested automatically.</p>
      <label>Market</label>
      <div class="segmented" id="market">
        ${Object.entries(MARKETS).map(([k, m]) => html`<button type="button" data-m="${k}" class="${k === market ? "on" : ""}">${m.label}</button>`)}
      </div>
      <form id="new">
        <label for="prompt">Your strategy</label>
        <textarea id="prompt" maxlength="4000" placeholder="For example: ${EXAMPLES[market][0]}" required></textarea>
        <div class="hint">Mention what to buy, when to buy or sell, and how often to check. Anything you leave out gets a sensible default that you'll see listed.</div>
        <div class="chips">${EXAMPLES[market].map((e) => html`<button type="button" class="chip">${e}</button>`)}</div>
        <button class="btn primary block" type="submit">Create strategy</button>
      </form>`);
    document.querySelectorAll("#market button").forEach((b) => (b.onclick = () => {
      const text = document.getElementById("prompt").value;
      market = b.dataset.m;
      localStorage.setItem("mp.market", market);
      draw();
      document.getElementById("prompt").value = text;
    }));
    document.querySelectorAll(".chip").forEach((c) => (c.onclick = () => (document.getElementById("prompt").value = c.textContent)));
    document.getElementById("new").onsubmit = async (e) => {
      e.preventDefault();
      const btn = e.target.querySelector("button[type=submit]");
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Claude is designing your strategy…';
      try {
        const res = await callFunction("generate-strategy", { prompt: document.getElementById("prompt").value, market });
        location.hash = `#/s/${res.strategy.id}`;
      } catch (err) {
        toast(err.message);
        btn.disabled = false;
        btn.textContent = "Create strategy";
      }
    };
  };
  draw();
}

// Human-readable rules -----------------------------------------------------

const FRACTION_KINDS = new Set(["return", "volatility", "drawdown"]);
function indicatorText(ind, other) {
  if (!ind) return "?";
  const w = ind.window;
  let t = {
    price: "price",
    sma: `${w}-day average`,
    ema: `${w}-day exponential average`,
    rsi: `RSI(${w})`,
    return: `${w}-day return`,
    volatility: `${w}-day volatility`,
    high: `${w}-day high`,
    low: `${w}-day low`,
    drawdown: `drop from ${w}-day high`,
    market_cap: "market cap",
  }[ind.kind];
  if (ind.kind === "const") {
    t = other && FRACTION_KINDS.has(other.kind) ? pct(ind.value, 1) : num(ind.value, 2);
  }
  if (ind.scale && ind.scale !== 1) t += ` × ${num(ind.scale, 3)}`;
  return t;
}
const OPS = { gt: "is above", lt: "is below", gte: "is at least", lte: "is at most", crosses_above: "crosses above", crosses_below: "crosses below" };
function groupText(g) {
  if (!g || !g.rules?.length) return null;
  const parts = g.rules.map((r) => `${indicatorText(r.left, r.right)} ${OPS[r.op] || r.op} ${indicatorText(r.right, r.left)}`);
  return parts.join(g.combine === "any" ? ", or " : ", and ");
}

function rulesView(spec) {
  const items = [];
  items.push(html`<div class="k">Assets</div><div>${spec.universe.map(displayTicker).join(", ")}</div>`);
  items.push(html`<div class="k">Checked</div><div>${{ daily: "Every trading day", weekly: "First trading day of each week", monthly: "First trading day of each month", quarterly: "First trading day of each quarter" }[spec.rebalance] || spec.rebalance}</div>`);
  const entry = groupText(spec.entry);
  items.push(html`<div class="k">Hold an asset when</div><div>${entry ? `its ${entry}` : "always"}</div>`);
  const exit = groupText(spec.exit);
  if (exit) items.push(html`<div class="k">Sell a held asset when</div><div>its ${exit}</div>`);
  const regime = groupText(spec.regime);
  if (regime) items.push(html`<div class="k">Market filter</div><div>Only invest while the benchmark's ${regime}. Otherwise everything goes to cash.</div>`);
  if (spec.ranking) items.push(html`<div class="k">Pick</div><div>${spec.ranking.top_n ? `The top ${spec.ranking.top_n}` : "All"} by ${spec.ranking.order === "asc" ? "lowest" : "highest"} ${indicatorText(spec.ranking.by)}</div>`);
  const weighting = spec.weighting === "fixed"
    ? `Fixed: ${(spec.fixed_weights || []).map((f) => `${displayTicker(f.ticker)} ${pct(f.weight, 0)}`).join(", ")}`
    : spec.weighting === "inverse_volatility" ? "More money in calmer assets (inverse volatility)" : "Equal weight";
  items.push(html`<div class="k">Weighting</div><div>${weighting}${spec.max_position_weight ? `, at most ${pct(spec.max_position_weight, 0)} each` : ""}${spec.cash_buffer ? `, ${pct(spec.cash_buffer, 0)} kept in cash` : ""}</div>`);
  items.push(html`<div class="k">Backtest</div><div>${spec.backtest_years ?? 5} years, ${num(spec.cost_pct ?? 0.1, 2)}% cost per trade</div>`);
  return html`<div class="rules">${items}</div>`;
}

// Chart ----------------------------------------------------------------------

function lineChart(series, { height = 190, money: ccy = null } = {}) {
  const all = series.flatMap((s) => s.points);
  if (all.length < 2) return html`<p class="muted small">Not enough data for a chart yet.</p>`;
  const W = 640, H = height, padL = 6, padR = 6, padT = 10, padB = 22;
  const t = (d) => new Date(d).getTime();
  const x0 = Math.min(...all.map((p) => t(p.d))), x1 = Math.max(...all.map((p) => t(p.d)));
  let y0 = Math.min(...all.map((p) => p.v)), y1 = Math.max(...all.map((p) => p.v));
  if (y0 === y1) { y0 -= 1; y1 += 1; }
  const X = (d) => padL + ((t(d) - x0) / Math.max(1, x1 - x0)) * (W - padL - padR);
  const Y = (v) => padT + (1 - (v - y0) / (y1 - y0)) * (H - padT - padB);
  const paths = series.map((s) => `<path d="${s.points.map((p, i) => `${i ? "L" : "M"}${X(p.d).toFixed(1)},${Y(p.v).toFixed(1)}`).join("")}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" stroke-linejoin="round" stroke-linecap="round"/>`).join("");
  const grid = [0.25, 0.5, 0.75].map((f) => `<line class="grid" x1="${padL}" x2="${W - padR}" y1="${padT + f * (H - padT - padB)}" y2="${padT + f * (H - padT - padB)}"/>`).join("");
  const id = `c${Math.random().toString(36).slice(2, 8)}`;
  const first = series[0].points;
  const label = (v) => (ccy ? money(v, ccy) : num(v, 0));
  setTimeout(() => {
    const svg = document.getElementById(id);
    const tip = document.getElementById(`${id}-tip`);
    const marker = svg?.querySelector(".marker");
    if (!svg) return;
    const move = (ev) => {
      const r = svg.getBoundingClientRect();
      const xt = x0 + ((ev.clientX - r.left) / r.width * W - padL) / (W - padL - padR) * (x1 - x0);
      const nearest = (pts) => pts.reduce((a, b) => (Math.abs(t(b.d) - xt) < Math.abs(t(a.d) - xt) ? b : a));
      const p = nearest(first);
      marker.setAttribute("x1", X(p.d)); marker.setAttribute("x2", X(p.d)); marker.style.display = "";
      tip.textContent = `${fmtDate(p.d)} · ` + series.map((s) => `${s.label} ${label(nearest(s.points).v)}`).join(" · ");
    };
    svg.addEventListener("pointermove", move);
    svg.addEventListener("pointerdown", move);
  }, 0);
  return html`
    <svg id="${id}" class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Value over time">
      ${raw(grid)}${raw(paths)}
      <line class="marker grid" x1="0" x2="0" y1="${padT}" y2="${H - padB}" style="display:none"/>
      <text x="${padL}" y="${H - 6}">${fmtDate(first[0].d)}</text>
      <text x="${W - padR}" y="${H - 6}" text-anchor="end">${fmtDate(first[first.length - 1].d)}</text>
    </svg>
    <div class="legend">${series.map((s) => html`<span><i style="background:${s.color}"></i>${s.label}</span>`)}</div>
    <div class="chart-tip" id="${id}-tip">Touch the chart to see values.</div>`;
}

// Recommendation block -----------------------------------------------------------

function recommendationView(rec, market, { calculator = false } = {}) {
  if (!rec) return html`<p class="muted">No recommendation yet. It appears after the first backtest.</p>`;
  const ccy = MARKETS[market]?.currency || "USD";
  const changes = rec.changes?.length ? html`<ul class="moves">${rec.changes.map((c) => html`<li><span><span class="act ${c.action}">${{ buy: "Buy", sell: "Sell", increase: "Add to", decrease: "Trim" }[c.action] || c.action}</span> ${displayTicker(c.ticker)}</span><span class="muted">${pct(c.from, 0)} → ${pct(c.to, 0)}</span></li>`)}</ul>` : html``;
  const n = rec.targets.length;
  return html`
    <div class="card-row"><div class="rec-head">${rec.summary}</div>${statusPill({ status: "ready", recommendation: rec })}</div>
    <div class="muted small">Based on the close of ${fmtDate(rec.as_of)}. Next check ${fmtDate(rec.next_rebalance)}.</div>
    ${rec.is_rebalance_day ? changes : html``}
    <details class="more"><summary>${n ? `What to hold (${n} ${n === 1 ? "asset" : "assets"})` : "What to hold"}</summary>
    <div class="table-wrap"><table>
      <thead><tr><th>Asset</th><th class="num">Target</th><th class="num">Last price</th>${calculator ? html`<th class="num">Amount</th>` : html``}</tr></thead>
      <tbody>
        ${rec.targets.map((t) => html`<tr><td>${displayTicker(t.ticker)}<div class="bar"><span style="width:${Math.round(t.weight * 100)}%"></span></div></td><td class="num">${pct(t.weight)}</td><td class="num">${num(t.price, 2)}</td>${calculator ? html`<td class="num calc" data-w="${t.weight}" data-p="${t.price}">–</td>` : html``}</tr>`)}
        ${rec.cash_weight > 0.0005 ? html`<tr><td class="muted">Cash</td><td class="num">${pct(rec.cash_weight)}</td><td></td>${calculator ? html`<td></td>` : html``}</tr>` : html``}
      </tbody>
    </table></div>
    ${calculator ? html`
      <label for="calc">How much would you invest? (${ccy})</label>
      <input id="calc" type="number" inputmode="decimal" min="0" placeholder="e.g. 10000">
      <div class="hint">Shows how many units to hold at the last price. Prices are in ${ccy}.</div>` : html``}
    </details>`;
}

function wireCalculator(market) {
  const input = document.getElementById("calc");
  if (!input) return;
  const whole = market !== "crypto";
  input.oninput = () => {
    const amount = Number(input.value) || 0;
    document.querySelectorAll("td.calc").forEach((td) => {
      const units = (amount * Number(td.dataset.w)) / Number(td.dataset.p);
      td.textContent = amount && units ? (whole ? `${Math.floor(units)} st` : num(units, 6)) : "–";
    });
  };
}

async function viewStrategy(id) {
  const s = check(await sb.from("strategies").select("*").eq("id", id).single());
  const bt = s.backtest || {};
  const m = bt.metrics;
  const bm = bt.benchmark_metrics;
  const series = [];
  if (bt.equity_curve?.length) series.push({ label: "Strategy", color: "var(--chart-1)", points: bt.equity_curve });
  if (bt.benchmark_curve?.length) series.push({ label: `Benchmark (${displayTicker(bt.benchmark_symbol)})`, color: "var(--chart-2)", width: 1.5, points: bt.benchmark_curve });

  render(html`
    <a href="#/" class="back">‹ Strategies</a>
    <div class="card-row" style="margin-top:6px">
      <div><h1>${s.name}</h1><div class="muted">${MARKETS[s.market]?.label}</div>${s.summary ? html`<p class="lead" style="margin-top:6px">${s.summary}</p>` : html``}</div>
      <button class="star ${s.is_favorite ? "on" : ""}" id="fav" aria-label="Favourite">${s.is_favorite ? "★" : "☆"}</button>
    </div>

    ${s.status === "pending" ? html`<div class="notice"><span class="spinner"></span> Backtesting… this usually takes a few minutes. This page updates by itself.</div>` : html``}
    ${s.status === "error" ? html`<div class="notice error"><b>Couldn't run this strategy.</b> ${s.error}<br><span class="small">Try refining it below, for example by naming different tickers.</span></div>` : html``}
    ${s.status === "ready" && s.error ? html`<div class="notice warn small">The latest refresh failed (${s.error}). Showing the previous results.</div>` : html``}

    ${s.recommendation ? html`<h2>Today</h2><div class="card">${recommendationView(s.recommendation, s.market, { calculator: true })}</div>` : html``}

    ${m ? html`
      <h2>Backtest</h2>
      <div class="card">
        <div class="muted small">${fmtDate(bt.backtest_start)} – ${fmtDate(bt.backtest_end)} · 10,000 invested</div>
        ${raw(lineChart(series)[RAW])}
        ${metricStats(m, bm)}
        <details class="more"><summary>More numbers</summary>
        <div class="stats" style="margin-top:4px">
          <div class="stat"><div class="label">Total return</div><div class="value ${tone(m.total_return)}">${pct(m.total_return, 0)}</div>${bm ? html`<div class="sub">Benchmark ${pct(bm.total_return, 0)}</div>` : html``}</div>
          <div class="stat"><div class="label">Volatility</div><div class="value">${pct(m.volatility)}</div>${bm ? html`<div class="sub">Benchmark ${pct(bm.volatility)}</div>` : html``}</div>
          <div class="stat"><div class="label">Invested</div><div class="value">${pct(m.exposure, 0)}</div><div class="sub">${num(m.trades, 0)} trades</div></div>
          <div class="stat"><div class="label">Sharpe</div><div class="value">${num(m.sharpe, 2)}</div>${bm ? html`<div class="sub">Benchmark ${num(bm.sharpe, 2)}</div>` : html``}</div>
        </div>
        </details>
        ${(bt.warnings || []).map((w) => html`<div class="notice warn small">${w}</div>`)}
        <p class="muted small">Past results don't predict future returns. Backtests assume trades at the next day's close and ${num(s.spec.cost_pct ?? 0.1, 2)}% cost per trade, and don't include taxes or dividends beyond what's in adjusted prices.</p>
      </div>` : html``}

    <h2>How it works</h2>
    <div class="card">
      ${s.explanation ? html`<p>${s.explanation}</p>` : html``}
      ${rulesView(s.spec)}
      ${s.assumptions?.length ? html`<div class="rules"><div class="k">Choices Claude made for you</div><ul class="plain">${s.assumptions.map((a) => html`<li>${a}</li>`)}</ul></div>` : html``}
      ${s.prompt ? html`<details class="small muted" style="margin-top:10px"><summary>Your description</summary><p style="white-space:pre-wrap">${s.prompt}</p></details>` : html``}
    </div>

    <h2>Change it</h2>
    <form class="card" id="refine">
      <textarea id="change" maxlength="4000" placeholder="e.g. Check weekly instead, and add NVDA" style="min-height:80px" required></textarea>
      <button class="btn block" type="submit">Update strategy</button>
    </form>

    <div class="btn-row stack" style="margin-top:28px">
      ${s.status === "ready" ? html`<a class="btn primary" href="#/paper/new?strategy=${s.id}">Paper trade this</a>` : html``}
      <button class="btn" id="rename">Rename</button>
      <button class="btn danger" id="delete">Delete</button>
    </div>
  `);
  wireCalculator(s.market);

  document.getElementById("fav").onclick = async () => {
    check(await sb.from("strategies").update({ is_favorite: !s.is_favorite }).eq("id", id));
    viewStrategy(id);
  };
  document.getElementById("rename").onclick = async () => {
    const name = prompt("New name", s.name);
    if (!name || !name.trim()) return;
    check(await sb.from("strategies").update({ name: name.trim().slice(0, 120) }).eq("id", id));
    viewStrategy(id);
  };
  document.getElementById("delete").onclick = async () => {
    if (!confirm(`Delete “${s.name}”? Paper portfolios that follow it will stop updating.`)) return;
    check(await sb.from("strategies").delete().eq("id", id));
    location.hash = "#/";
  };
  document.getElementById("refine").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Updating…';
    try {
      await callFunction("generate-strategy", { prompt: document.getElementById("change").value, strategy_id: id });
      viewStrategy(id);
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = "Update strategy";
    }
  };

  if (s.status === "pending") {
    const started = Date.now();
    const poll = async () => {
      const { data } = await sb.from("strategies").select("status").eq("id", id).single();
      if (location.hash !== `#/s/${id}`) return;
      if (data && data.status !== "pending") return viewStrategy(id);
      if (Date.now() - started < 20 * 60 * 1000) pollTimer = setTimeout(poll, 10000);
    };
    pollTimer = setTimeout(poll, 10000);
  }
}

// --------------------------------------------------------------------------
// Today
// --------------------------------------------------------------------------

async function viewToday() {
  const strategies = check(await sb.from("strategies")
    .select("id,name,market,recommendation,is_favorite,status")
    .eq("status", "ready").order("is_favorite", { ascending: false }).order("name"));
  const withRec = strategies.filter((s) => s.recommendation);
  const trading = withRec.filter((s) => ["trade", "rebalance"].includes(s.recommendation.action));
  render(html`
    <h1>Today</h1>
    <p class="lead">What each strategy says to do. Updated every morning.</p>
    ${withRec.length === 0 ? html`<div class="card"><p class="muted">No recommendations yet. <a href="#/new">Create a strategy</a> and they appear here after its first backtest.</p></div>` : html``}
    ${trading.length ? html`<div class="notice"><b>${trading.length}</b> of ${withRec.length} strategies want you to trade today.</div>` : withRec.length ? html`<div class="notice">No trades needed today. Everything is on hold.</div>` : html``}
    ${withRec.map((s) => html`
      <div class="card">
        <div class="card-row" style="margin-bottom:10px"><h3><a href="#/s/${s.id}">${s.is_favorite ? "★ " : ""}${s.name}</a></h3><span class="pill">${MARKETS[s.market]?.short}</span></div>
        ${recommendationView(s.recommendation, s.market)}
      </div>`)}
  `);
}

// --------------------------------------------------------------------------
// Paper portfolios
// --------------------------------------------------------------------------

async function viewPaper() {
  const portfolios = check(await sb.from("paper_portfolios")
    .select("id,name,currency,starting_cash,value,status,valued_at,error,strategies(name,market)")
    .order("created_at", { ascending: false }));
  render(html`
    <h1>Paper portfolios</h1>
    <p class="lead">Pretend money that follows a strategy automatically.</p>
    ${portfolios.length ? html`<a class="btn primary block" style="margin:0 0 8px" href="#/paper/new">+ New paper portfolio</a>` : html``}
    ${portfolios.length === 0 ? html`<div class="card"><p class="muted">No paper portfolios yet.</p><a class="btn primary block" href="#/paper/new">Start one</a></div>` : html``}
    ${portfolios.map((p) => {
      const ret = p.value && p.starting_cash ? p.value / p.starting_cash - 1 : null;
      return html`
        <a class="card" href="#/p/${p.id}">
          <div class="card-row">
            <div><h3>${p.name}</h3><div class="muted small">Follows ${p.strategies?.name || "a deleted strategy"}</div></div>
            ${p.status === "pending" ? html`<span class="pill pending">Starting…</span>` : p.status === "paused" ? html`<span class="pill">Paused</span>` : html``}
          </div>
          <div class="stats">
            <div class="stat"><div class="label">Value</div><div class="value money">${money(p.value, p.currency)}</div></div>
            <div class="stat"><div class="label">Return</div><div class="value ${tone(ret)}">${signedPct(ret)}</div></div>
          </div>
          <div class="muted small" style="margin-top:8px">Updated ${fmtDate(p.valued_at)}</div>
        </a>`;
    })}
  `);
}

async function viewNewPortfolio(strategyId) {
  const strategies = check(await sb.from("strategies").select("id,name,market").eq("status", "ready").order("name"));
  if (!strategies.length) {
    return render(html`<a href="#/paper" class="back">‹ Paper</a><h1>New paper portfolio</h1>
      <div class="card"><p class="muted">You need a backtested strategy first.</p><a class="btn primary block" href="#/new">Create a strategy</a></div>`);
  }
  const lastCcy = localStorage.getItem("mp.currency") || "SEK";
  render(html`
    <a href="#/paper" class="back">‹ Paper</a>
    <h1>New paper portfolio</h1>
    <form id="np">
      <label for="strategy">Strategy to follow</label>
      <select id="strategy">${strategies.map((s) => html`<option value="${s.id}" ${s.id === strategyId ? raw("selected") : ""}>${s.name} (${MARKETS[s.market]?.short})</option>`)}</select>
      <label for="name">Name</label>
      <input id="name" maxlength="120" required>
      <div class="row">
        <div><label for="cash">Starting cash</label><input id="cash" type="number" inputmode="decimal" min="1" step="any" value="100000" required></div>
        <div><label for="ccy">Currency</label><select id="ccy">${["SEK", "USD", "EUR"].map((c) => html`<option ${c === lastCcy ? raw("selected") : ""}>${c}</option>`)}</select></div>
      </div>
      <label class="check"><input type="checkbox" id="fees"> Include trading fees</label>
      <div id="feebox" hidden>
        <div class="row">
          <div><label for="feepct">Fee per trade (%)</label><input id="feepct" type="number" inputmode="decimal" min="0" max="5" step="any" value="0.25"></div>
          <div><label for="feemin">Minimum fee</label><input id="feemin" type="number" inputmode="decimal" min="0" step="any" value="1"></div>
        </div>
        <div class="hint">For example Avanza or Nordnet Mini: 0.25%, minimum 1 kr. The minimum is in the portfolio's currency.</div>
      </div>
      <label class="check" id="wholebox"><input type="checkbox" id="whole" checked> Whole shares only (stocks)</label>
      <div class="hint">Stocks are bought in whole shares like at a real broker. Crypto can always be fractional. Foreign prices are converted at the latest exchange rate.</div>
      <button class="btn primary block" type="submit">Start paper trading</button>
    </form>`);
  const sel = document.getElementById("strategy");
  const nameInput = document.getElementById("name");
  const syncName = () => {
    const s = strategies.find((x) => x.id === sel.value);
    nameInput.value = `Paper: ${s.name}`.slice(0, 120);
    document.getElementById("wholebox").hidden = s.market === "crypto";
  };
  sel.onchange = syncName;
  syncName();
  document.getElementById("fees").onchange = (e) => (document.getElementById("feebox").hidden = !e.target.checked);
  document.getElementById("np").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button[type=submit]");
    btn.disabled = true;
    const currency = document.getElementById("ccy").value;
    localStorage.setItem("mp.currency", currency);
    const fees = document.getElementById("fees").checked;
    const startingCash = Number(document.getElementById("cash").value);
    try {
      const row = check(await sb.from("paper_portfolios").insert({
        name: nameInput.value.trim(),
        strategy_id: sel.value,
        currency,
        starting_cash: startingCash,
        cash: startingCash,
        fees_enabled: fees,
        fee_pct: fees ? Number(document.getElementById("feepct").value) || 0 : 0,
        fee_min: fees ? Number(document.getElementById("feemin").value) || 0 : 0,
        whole_shares: document.getElementById("whole").checked,
      }).select("id").single());
      callFunction("request-update", {}).catch(() => {});
      location.hash = `#/p/${row.id}`;
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
    }
  };
}

async function viewPortfolio(id) {
  const [p, trades, snaps] = await Promise.all([
    sb.from("paper_portfolios").select("*, strategies(id,name,market,recommendation)").eq("id", id).single().then(check),
    sb.from("paper_trades").select("*").eq("portfolio_id", id).order("trade_date", { ascending: false }).order("id", { ascending: false }).limit(100).then(check),
    sb.from("paper_snapshots").select("date,value").eq("portfolio_id", id).order("date").then(check),
  ]);
  const ccy = p.currency;
  const ret = p.value && p.starting_cash ? p.value / p.starting_cash - 1 : null;
  const holdings = p.holdings || [];
  const invested = holdings.reduce((a, h) => a + (h.value || 0), 0);
  const fees = trades.reduce((a, t) => a + Number(t.fee || 0), 0);
  const points = snaps.map((s) => ({ d: s.date, v: Number(s.value) }));
  if (points.length) points.unshift({ d: p.created_at.slice(0, 10), v: Number(p.starting_cash) });

  render(html`
    <a href="#/paper" class="back">‹ Paper</a>
    <h1>${p.name}</h1>
    <div class="muted small">Follows ${p.strategies ? html`<a href="#/s/${p.strategies.id}">${p.strategies.name}</a>` : "a deleted strategy"} · started ${fmtDate(p.created_at)} with ${money(p.starting_cash, ccy)}</div>
    ${p.status === "pending" ? html`<div class="notice"><span class="spinner"></span> Waiting for the first run. It buys at the latest close as soon as the jobs run (usually within minutes if instant runs are set up, otherwise by the next scheduled run).</div>` : html``}
    ${p.status === "paused" ? html`<div class="notice">Paused. It keeps its positions but doesn't trade or update.</div>` : html``}
    ${p.error ? html`<div class="notice error small">Last update failed: ${p.error}</div>` : html``}
    <div class="stats">
      <div class="stat"><div class="label">Value</div><div class="value money">${money(p.value, ccy)}</div></div>
      <div class="stat"><div class="label">Return</div><div class="value ${tone(ret)}">${signedPct(ret, 2)}</div><div class="sub">${money(p.value - p.starting_cash, ccy)}</div></div>
      <div class="stat"><div class="label">Cash</div><div class="value money">${money(p.cash, ccy)}</div><div class="sub">${p.value ? pct(p.cash / p.value, 0) : "–"}</div></div>
    </div>
    ${points.length > 1 ? html`<div class="card">${raw(lineChart([{ label: "Value", color: "var(--chart-1)", points }], { money: ccy })[RAW])}</div>` : html``}

    <h2>Holdings</h2>
    <div class="card">
      ${holdings.length ? html`<div class="table-wrap"><table>
        <thead><tr><th>Asset</th><th class="num">Units</th><th class="num">Price</th><th class="num">Value (${ccy})</th><th class="num">Share</th></tr></thead>
        <tbody>${holdings.map((h) => html`<tr><td>${displayTicker(h.ticker)}</td><td class="num">${num(h.quantity, 6)}</td><td class="num">${num(h.price, 2)}</td><td class="num">${num(h.value, 0)}</td><td class="num">${p.value ? pct(h.value / p.value, 0) : "–"}</td></tr>`)}</tbody>
      </table></div>
      <p class="muted small">Prices in ${ccy}. Valued at the close of ${fmtDate(p.valued_at)}${p.fx_rate && p.fx_rate !== 1 ? `, exchange rate ${num(p.fx_rate, 4)}` : ""}. Invested ${money(invested, ccy)}.</p>`
      : html`<p class="muted">All in cash.</p>`}
    </div>

    <h2>Trades</h2>
    <div class="card">
      ${trades.length ? html`<div class="table-wrap"><table>
        <thead><tr><th>Date</th><th>Trade</th><th class="num">Units</th><th class="num">Price</th><th class="num">Fee</th></tr></thead>
        <tbody>${trades.map((t) => html`<tr><td>${shortDate(t.trade_date)}</td><td class="${t.side === "buy" ? "good" : "bad"}">${t.side === "buy" ? "Buy" : "Sell"} ${displayTicker(t.ticker)}</td><td class="num">${num(t.quantity, 6)}</td><td class="num">${num(t.price, 2)}</td><td class="num">${num(t.fee, 2)}</td></tr>`)}</tbody>
      </table></div>
      ${p.fees_enabled ? html`<p class="muted small">Fees paid: ${money(fees, ccy, 2)} (${num(p.fee_pct, 3)}%, min ${money(p.fee_min, ccy, 2)}).</p>` : html`<p class="muted small">No fees.</p>`}`
      : html`<p class="muted">No trades yet.</p>`}
    </div>

    <div class="btn-row">
      ${p.status !== "pending" ? html`<button class="btn" id="pause">${p.status === "paused" ? "Resume" : "Pause"}</button>` : html``}
      <button class="btn danger" id="delete">Delete</button>
    </div>
  `);
  const pause = document.getElementById("pause");
  if (pause) pause.onclick = async () => {
    check(await sb.from("paper_portfolios").update({ status: p.status === "paused" ? "active" : "paused" }).eq("id", id));
    viewPortfolio(id);
  };
  document.getElementById("delete").onclick = async () => {
    if (!confirm(`Delete “${p.name}” and its history?`)) return;
    check(await sb.from("paper_portfolios").delete().eq("id", id));
    location.hash = "#/paper";
  };
  if (p.status === "pending") {
    const started = Date.now();
    const poll = async () => {
      const { data } = await sb.from("paper_portfolios").select("status").eq("id", id).single();
      if (location.hash !== `#/p/${id}`) return;
      if (data && data.status !== "pending") return viewPortfolio(id);
      if (Date.now() - started < 20 * 60 * 1000) pollTimer = setTimeout(poll, 10000);
    };
    pollTimer = setTimeout(poll, 10000);
  }
}

// --------------------------------------------------------------------------
// Account
// --------------------------------------------------------------------------

async function viewAccount() {
  const { data } = await sb.auth.getUser();
  render(html`
    <h1>Account</h1>
    <div class="card">
      <p>Signed in as <b>${data.user?.email}</b></p>
      <button class="btn block" id="signout">Sign out</button>
    </div>
    <div class="card small">
      <h3>Add to your home screen</h3>
      <p class="muted">iPhone: tap Share, then “Add to Home Screen”. Android: open the browser menu and choose “Add to Home screen” or “Install app”.</p>
    </div>
    <div class="card small">
      <h3>About the numbers</h3>
      <p class="muted">Prices come from free sources (Yahoo Finance and the ECB) and update once a day. Strategies decide on a day's close and trade at the next close. This is a tool for testing ideas, not financial advice.</p>
    </div>`);
  document.getElementById("signout").onclick = () => sb.auth.signOut();
}
