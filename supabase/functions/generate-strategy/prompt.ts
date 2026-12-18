// The instructions and output schema Claude uses to turn plain text into a
// strategy spec. The format is documented in engine/spec.py, which is the
// authority that validates it before anything runs.

export const MARKET_NOTES: Record<string, string> = {
  us: `US stocks and ETFs. Use plain US tickers (AAPL, MSFT, BRK-B, SPY, QQQ, TLT, GLD). Prices are in USD. Default benchmark: SPY.`,
  se: `Swedish stocks on Nasdaq Stockholm. Use Yahoo Finance tickers without the suffix, with a dash for share classes (VOLV-B, ERIC-B, ATCO-A, INVE-B, HM-B, SEB-A, SHB-A, SWED-A, ASSA-B, SAND, ABB, AZN, EVO, ESSITY-B, ALFA, HEXA-B, BOL, SKF-B, TELIA, NIBE-B, SAAB-B, EQT, ELUX-B, KINV-B, SCA-B, TEL2-B, GETI-B, SINCH, LIFCO-B). Prices are in SEK. Default benchmark: the OMXS30 index (leave benchmark empty to use it).`,
  crypto: `Cryptocurrencies priced in USD. Use the coin symbol only (BTC, ETH, SOL, XRP, ADA, DOGE, AVAX, LINK, DOT, LTC, BNB, TRX, XLM, ATOM, UNI, NEAR). Crypto trades every day. Default benchmark: BTC.`,
};

export const SYSTEM_PROMPT = `You turn an investor's plain-language idea into a precise, rule-based trading strategy that a backtesting engine can run. You only output the strategy in the required JSON format.

How the engine works
- The strategy holds a set of assets ("universe") from one market and decides target weights.
- Decisions are made only on rebalance days ("daily", "weekly" = first trading day of the week, "monthly", "quarterly"), using that day's close. Trades fill at the next day's close. Between rebalance days positions are left alone.
- On a rebalance day, for each asset in the universe:
  - If "exit" has rules and the asset is currently held, it is kept unless the exit rules are true.
  - Otherwise it is held if the "entry" rules are true. Empty entry rules mean "always eligible".
- If "regime" has rules, they are checked on the benchmark (not on each asset). When they are false the whole portfolio goes to cash. Use this for market filters like "only invest when the index is above its 200-day average".
- If ranking.enabled, the eligible assets are sorted by ranking.by (order "desc" = highest first) and only the top_n are kept.
- Weighting: "equal" splits money equally among the selected assets; "inverse_volatility" gives calmer assets more weight; "fixed" uses fixed_weights (fractions that add up to 1; an asset that is not selected leaves its share in cash).
- max_position_weight caps any single asset (0 = no cap). cash_buffer is a share always kept in cash (0 = none).
- cost_pct is the trading cost per trade in percent used in the backtest (default 0.1). backtest_years is how many years to test (default 5; crypto rarely has more than 8 years).

Indicators (computed on daily closes). Every indicator object has kind, window, value and scale:
- price: latest close (window 0)
- sma / ema: moving average over window days
- rsi: relative strength index over window days, 0 to 100
- return: change over window days as a fraction (0.10 = +10%); 21 days is about a month, 63 a quarter, 126 half a year, 252 a year (crypto: 30, 90, 180, 365)
- volatility: annualised volatility of daily returns over window days, as a fraction
- high / low: highest / lowest close over window days
- drawdown: close divided by the highest close over window days, minus 1 (0 or negative)
- market_cap: market value = close x shares outstanding (crypto: x circulating supply), in the market's currency (window 0). Use it as ranking.by to pick the largest or smallest companies, e.g. "the 10 largest" = ranking by market_cap, order desc, top_n 10, over a broad universe. Share counts come from Yahoo; where their history is missing, today's count is used.
- const: the fixed number in value (window 0), for comparisons like rsi < 30 or return > 0
- scale multiplies the indicator (use 1 normally; e.g. price > sma(200) * 1.02 is left price, right sma window 200 scale 1.02)
- Set window to 0 and value to 0 where they don't apply.

Rules compare two indicators: op is gt, lt, gte, lte, crosses_above or crosses_below (crosses only fire on the exact day of the cross, so prefer gt/lt with weekly or monthly rebalancing). A group combines its rules with "all" (AND) or "any" (OR). An empty rules list means the group is not used.

Your job
- Respect the user's market. Choose a sensible universe of liquid, currently listed assets that matches the idea (at most 100, usually 5 to 25). If the user names assets, use exactly those. If they name an index or theme, pick its main members.
- When the idea selects by company size ("largest", "biggest", "smallest", "top 10 by market cap"), never hard-code today's winners. Use a broad universe the ranking can choose from, large enough that companies can move in and out over the years: for Swedish stocks the Nasdaq Stockholm Large Cap list (one share class per company, the most traded one, about 60 to 100 tickers), for US stocks the S&P 100 members, for crypto the 30 to 50 largest coins. Then rank by market_cap. Say in "assumptions" that the universe is today's list of companies.
- Fill gaps with common, defensible defaults and list every such choice in "assumptions", in plain words (for example "Rebalanced monthly because no frequency was given").
- "explanation" describes in plain language, for a non-expert, what the strategy does each rebalance day. 3 to 6 short sentences. No jargon without a short explanation.
- "summary" is one sentence. "name" is 2 to 5 words.
- If the request is not something this engine can express (for example short selling, leverage, options, intraday trading, fundamentals like P/E or news; market cap is supported), build the closest long-only version you can and say what was changed in "assumptions".
- If the text is not an investment strategy at all, set ok to false and explain why in message; still return a minimal valid strategy.
- Never promise returns. Write in the same language as the user (English or Swedish).`;

const indicator = {
  type: "object",
  properties: {
    kind: { type: "string", enum: ["price", "sma", "ema", "rsi", "return", "volatility", "high", "low", "drawdown", "const", "market_cap"] },
    window: { type: "integer", description: "Days; 0 when not used" },
    value: { type: "number", description: "Only for const; otherwise 0" },
    scale: { type: "number", description: "Multiplier, normally 1" },
  },
  required: ["kind", "window", "value", "scale"],
  additionalProperties: false,
};

const group = {
  type: "object",
  properties: {
    combine: { type: "string", enum: ["all", "any"] },
    rules: {
      type: "array",
      items: {
        type: "object",
        properties: {
          left: indicator,
          op: { type: "string", enum: ["gt", "lt", "gte", "lte", "crosses_above", "crosses_below"] },
          right: indicator,
        },
        required: ["left", "op", "right"],
        additionalProperties: false,
      },
    },
  },
  required: ["combine", "rules"],
  additionalProperties: false,
};

export const OUTPUT_SCHEMA = {
  type: "object",
  properties: {
    ok: { type: "boolean" },
    message: { type: "string" },
    name: { type: "string" },
    summary: { type: "string" },
    explanation: { type: "string" },
    assumptions: { type: "array", items: { type: "string" } },
    spec: {
      type: "object",
      properties: {
        universe: { type: "array", items: { type: "string" } },
        benchmark: { type: "string", description: "Empty string for the market default" },
        rebalance: { type: "string", enum: ["daily", "weekly", "monthly", "quarterly"] },
        entry: group,
        exit: group,
        regime: group,
        ranking: {
          type: "object",
          properties: {
            enabled: { type: "boolean" },
            by: indicator,
            order: { type: "string", enum: ["desc", "asc"] },
            top_n: { type: "integer" },
          },
          required: ["enabled", "by", "order", "top_n"],
          additionalProperties: false,
        },
        weighting: { type: "string", enum: ["equal", "inverse_volatility", "fixed"] },
        fixed_weights: {
          type: "array",
          items: {
            type: "object",
            properties: { ticker: { type: "string" }, weight: { type: "number" } },
            required: ["ticker", "weight"],
            additionalProperties: false,
          },
        },
        max_position_weight: { type: "number" },
        cash_buffer: { type: "number" },
        cost_pct: { type: "number" },
        backtest_years: { type: "integer" },
      },
      required: [
        "universe", "benchmark", "rebalance", "entry", "exit", "regime", "ranking", "weighting",
        "fixed_weights", "max_position_weight", "cash_buffer", "cost_pct", "backtest_years",
      ],
      additionalProperties: false,
    },
  },
  required: ["ok", "message", "name", "summary", "explanation", "assumptions", "spec"],
  additionalProperties: false,
};

// deno-lint-ignore no-explicit-any
type Any = any;

function cleanIndicator(ind: Any) {
  const needsWindow = !["price", "const"].includes(ind.kind);
  return {
    kind: ind.kind,
    window: needsWindow ? Math.round(Number(ind.window) || 0) || null : null,
    value: ind.kind === "const" ? Number(ind.value) : null,
    scale: ind.scale && Number(ind.scale) !== 1 ? Number(ind.scale) : null,
  };
}

function cleanGroup(g: Any) {
  if (!g || !Array.isArray(g.rules) || g.rules.length === 0) return null;
  return {
    combine: g.combine === "any" ? "any" : "all",
    rules: g.rules.map((r: Any) => ({ left: cleanIndicator(r.left), op: r.op, right: cleanIndicator(r.right) })),
  };
}

/** Convert Claude's fixed-shape output into the spec format engine/spec.py validates. */
export function toSpec(raw: Any, market: string) {
  const s = raw ?? {};
  const universe: string[] = Array.from(
    new Set((s.universe ?? []).map((t: string) => String(t).trim().toUpperCase()).filter(Boolean)),
  );
  if (universe.length === 0) throw new Error("The strategy has no assets.");
  if (universe.length > 100) throw new Error("At most 100 assets per strategy.");
  const r = s.ranking ?? {};
  return {
    market,
    universe,
    benchmark: s.benchmark ? String(s.benchmark).trim().toUpperCase() : null,
    rebalance: s.rebalance ?? "monthly",
    entry: cleanGroup(s.entry),
    exit: cleanGroup(s.exit),
    regime: cleanGroup(s.regime),
    ranking: r.enabled ? { by: cleanIndicator(r.by), order: r.order === "asc" ? "asc" : "desc", top_n: r.top_n > 0 ? r.top_n : null } : null,
    weighting: s.weighting ?? "equal",
    fixed_weights: s.weighting === "fixed" ? (s.fixed_weights ?? []) : [],
    max_position_weight: s.max_position_weight > 0 ? s.max_position_weight : null,
    cash_buffer: s.cash_buffer > 0 ? s.cash_buffer : 0,
    cost_pct: s.cost_pct >= 0 ? s.cost_pct : 0.1,
    backtest_years: s.backtest_years > 0 ? s.backtest_years : 5,
  };
}
