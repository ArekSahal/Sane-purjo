"""The strategy rule format ("spec") and its validation.

A strategy is plain JSON, never code, so nothing an AI model writes is ever
executed. Claude turns the user's text into this format (see
supabase/functions/generate-strategy), and this module is the authority that
checks and normalises it before anything runs.

Shape of a normalised spec::

    {
      "market": "us" | "se" | "crypto",
      "universe": ["AAPL", "MSFT"],          # tickers in the market's own form
      "benchmark": "SPY" | None,             # None = market default
      "rebalance": "daily" | "weekly" | "monthly" | "quarterly",
      "entry":  Group | None,                # when an asset may be held (None = always)
      "exit":   Group | None,                # when a held asset must be sold (None = when entry stops)
      "regime": Group | None,                # checked on the benchmark; false = all cash
      "ranking": {"by": Indicator, "order": "desc"|"asc", "top_n": int} | None,
      "weighting": "equal" | "inverse_volatility" | "fixed",
      "fixed_weights": [{"ticker": "AAPL", "weight": 0.6}, ...],   # only for "fixed"
      "max_position_weight": float | None,   # e.g. 0.25
      "cash_buffer": float,                  # share always kept in cash, 0..0.9
      "cost_pct": float,                     # backtest trading cost per trade, in percent
      "backtest_years": int,
    }

    Group     = {"combine": "all" | "any", "rules": [Rule, ...]}
    Rule      = {"left": Indicator, "op": OP, "right": Indicator}
    Indicator = {"kind": KIND, "window": int | None, "value": float | None, "scale": float | None}
"""

import math
import re

MARKETS = {
    "us": {"label": "US stocks", "currency": "USD", "benchmark": "SPY", "periods_per_year": 252},
    "se": {"label": "Swedish stocks", "currency": "SEK", "benchmark": "^OMX", "periods_per_year": 252},
    "crypto": {"label": "Crypto", "currency": "USD", "benchmark": "BTC", "periods_per_year": 365},
}

# kind -> needs a window
INDICATOR_KINDS = {
    "price": False,       # latest close
    "sma": True,          # simple moving average of the close
    "ema": True,          # exponential moving average
    "rsi": True,          # relative strength index, 0-100
    "return": True,       # % change over the window, as a fraction (0.1 = +10%)
    "volatility": True,   # annualised volatility of daily returns, as a fraction
    "high": True,         # highest close in the window
    "low": True,          # lowest close in the window
    "drawdown": True,     # close / highest close in window - 1 (0 or negative)
    "const": False,       # a fixed number in "value"
    "market_cap": False,  # close x shares outstanding (stocks) or circulating supply (crypto)
}
OPS = {"gt", "lt", "gte", "lte", "crosses_above", "crosses_below"}
REBALANCE = ["daily", "weekly", "monthly", "quarterly"]
WEIGHTINGS = {"equal", "inverse_volatility", "fixed"}

MAX_UNIVERSE = 100
MAX_WINDOW = 500
MAX_RULES = 12


class SpecError(ValueError):
    """The spec can't be run. `problems` lists every issue found."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


_TICKER_RE = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^&]{0,19}$")


def normalize_ticker(market, ticker):
    """Put a ticker into the form the data layer expects for its market.

    us:     "brk.b" -> "BRK-B"
    se:     "Volvo B" / "VOLV B" / "volv-b" -> "VOLV-B.ST"  (Yahoo's Stockholm suffix)
    crypto: "BTCUSDT" / "btc-usd" / "BTC" -> "BTC"
    """
    t = str(ticker or "").strip().upper()
    if not t:
        return ""
    if market == "us":
        return t.replace(".", "-").replace(" ", "-")
    if market == "se":
        if t.startswith("^"):
            return t
        if t.endswith(".ST"):
            t = t[:-3]
        return t.replace(" ", "-").replace(".", "-") + ".ST"
    if market == "crypto":
        t = t.replace("/", "").replace("-", "").replace(" ", "")
        for quote in ("USDT", "USDC", "BUSD", "FDUSD", "USD"):
            if t.endswith(quote) and len(t) > len(quote):
                return t[: -len(quote)]
        return t
    return t


def _num(value, name, problems, lo=None, hi=None, default=None, allow_none=True):
    if value is None or value == "":
        if allow_none:
            return default
        problems.append(f"{name} is missing")
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        problems.append(f"{name} must be a number")
        return default
    if math.isnan(number) or math.isinf(number):
        problems.append(f"{name} must be a finite number")
        return default
    if lo is not None and number < lo or hi is not None and number > hi:
        problems.append(f"{name} must be between {lo} and {hi}")
        return default
    return number


def _indicator(raw, where, problems):
    if not isinstance(raw, dict):
        problems.append(f"{where} must be an indicator object")
        return None
    kind = str(raw.get("kind") or "").lower()
    if kind not in INDICATOR_KINDS:
        problems.append(f"{where}: unknown indicator {kind!r}")
        return None
    out = {"kind": kind, "window": None, "value": None, "scale": None}
    if INDICATOR_KINDS[kind]:
        window = _num(raw.get("window"), f"{where}.window", problems, 1, MAX_WINDOW, allow_none=False)
        if window is not None:
            out["window"] = int(window)
            if kind in ("rsi", "volatility") and out["window"] < 2:
                problems.append(f"{where}: {kind} needs a window of at least 2")
    if kind == "const":
        out["value"] = _num(raw.get("value"), f"{where}.value", problems, allow_none=False)
    scale = _num(raw.get("scale"), f"{where}.scale", problems, 0.01, 100)
    if scale is not None and scale != 1:
        out["scale"] = scale
    return out


def _group(raw, where, problems):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        problems.append(f"{where} must be an object with 'combine' and 'rules'")
        return None
    combine = str(raw.get("combine") or "all").lower()
    if combine not in ("all", "any"):
        problems.append(f"{where}.combine must be 'all' or 'any'")
        combine = "all"
    rules_raw = raw.get("rules") or []
    if not isinstance(rules_raw, list):
        problems.append(f"{where}.rules must be a list")
        return None
    if not rules_raw:
        return None
    if len(rules_raw) > MAX_RULES:
        problems.append(f"{where} has more than {MAX_RULES} rules")
    rules = []
    for i, r in enumerate(rules_raw[:MAX_RULES]):
        rw = f"{where}.rules[{i}]"
        if not isinstance(r, dict):
            problems.append(f"{rw} must be an object")
            continue
        op = str(r.get("op") or "").lower()
        if op not in OPS:
            problems.append(f"{rw}: unknown comparison {op!r}")
            continue
        left = _indicator(r.get("left"), f"{rw}.left", problems)
        right = _indicator(r.get("right"), f"{rw}.right", problems)
        if left and right:
            rules.append({"left": left, "op": op, "right": right})
    return {"combine": combine, "rules": rules} if rules else None


def validate_spec(raw):
    """Return a normalised copy of `raw` or raise SpecError listing every problem."""
    problems = []
    if not isinstance(raw, dict):
        raise SpecError(["The strategy must be a JSON object"])

    market = str(raw.get("market") or "").lower()
    if market not in MARKETS:
        raise SpecError([f"market must be one of {', '.join(MARKETS)}"])

    universe = []
    for t in raw.get("universe") or []:
        n = normalize_ticker(market, t)
        if n and n not in universe:
            if not _TICKER_RE.match(n):
                problems.append(f"{t!r} is not a valid ticker")
                continue
            universe.append(n)
    if not universe:
        problems.append("Pick at least one asset")
    if len(universe) > MAX_UNIVERSE:
        problems.append(f"At most {MAX_UNIVERSE} assets per strategy")

    benchmark = raw.get("benchmark")
    benchmark = normalize_ticker(market, benchmark) if benchmark else None
    if market == "se" and benchmark and benchmark.endswith(".ST") and benchmark[:-3] in ("OMX", "OMXS30", "OMXS30GI"):
        benchmark = "^OMX"

    rebalance = str(raw.get("rebalance") or "monthly").lower()
    if rebalance not in REBALANCE:
        problems.append(f"rebalance must be one of {', '.join(REBALANCE)}")
        rebalance = "monthly"

    ranking = None
    if raw.get("ranking"):
        r = raw["ranking"]
        by = _indicator(r.get("by"), "ranking.by", problems) if isinstance(r, dict) else None
        order = str((r or {}).get("order") or "desc").lower() if isinstance(r, dict) else "desc"
        if order not in ("asc", "desc"):
            problems.append("ranking.order must be 'asc' or 'desc'")
        top_n = _num((r or {}).get("top_n") if isinstance(r, dict) else None, "ranking.top_n", problems, 1, MAX_UNIVERSE)
        if by:
            ranking = {"by": by, "order": order, "top_n": int(top_n) if top_n else None}

    weighting = str(raw.get("weighting") or "equal").lower()
    if weighting not in WEIGHTINGS:
        problems.append(f"weighting must be one of {', '.join(sorted(WEIGHTINGS))}")
        weighting = "equal"
    fixed = []
    if weighting == "fixed":
        for item in raw.get("fixed_weights") or []:
            if not isinstance(item, dict):
                continue
            t = normalize_ticker(market, item.get("ticker"))
            w = _num(item.get("weight"), f"weight for {t}", problems, 0, 100)
            if t and w:
                fixed.append({"ticker": t, "weight": w})
        total = sum(f["weight"] for f in fixed)
        if total <= 0:
            problems.append("Fixed weighting needs weights above zero")
        else:
            if total > 1.0001:  # given in percent or not summing to 1: scale to 100%
                fixed = [{"ticker": f["ticker"], "weight": f["weight"] / total} for f in fixed]
            for f in fixed:
                if f["ticker"] not in universe:
                    universe.append(f["ticker"])

    spec = {
        "market": market,
        "universe": universe,
        "benchmark": benchmark,
        "rebalance": rebalance,
        "entry": _group(raw.get("entry"), "entry", problems),
        "exit": _group(raw.get("exit"), "exit", problems),
        "regime": _group(raw.get("regime"), "regime", problems),
        "ranking": ranking,
        "weighting": weighting,
        "fixed_weights": fixed,
        "max_position_weight": _num(raw.get("max_position_weight"), "max_position_weight", problems, 0.01, 1),
        "cash_buffer": _num(raw.get("cash_buffer"), "cash_buffer", problems, 0, 0.9, default=0.0),
        "cost_pct": _num(raw.get("cost_pct"), "cost_pct", problems, 0, 5, default=0.1),
        "backtest_years": int(_num(raw.get("backtest_years"), "backtest_years", problems, 1, 25, default=5)),
    }
    if problems:
        raise SpecError(problems)
    return spec


def benchmark_for(spec):
    return spec.get("benchmark") or MARKETS[spec["market"]]["benchmark"]


def _iter_indicators(spec):
    for key in ("entry", "exit", "regime"):
        group = spec.get(key)
        for rule in (group or {}).get("rules", []):
            yield rule["left"]
            yield rule["right"]
    if spec.get("ranking"):
        yield spec["ranking"]["by"]


def uses_market_cap(spec):
    return any(ind["kind"] == "market_cap" for ind in _iter_indicators(spec))


def warmup_bars(spec):
    """Bars of history needed before the first trading day."""
    longest = max([ind.get("window") or 1 for ind in _iter_indicators(spec)] + [1])
    if spec.get("weighting") == "inverse_volatility":
        longest = max(longest, 63)
    return longest + 2
