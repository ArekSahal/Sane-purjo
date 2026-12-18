"""Indicators and rule evaluation on a close-price table (dates x tickers).

`shares` is an optional table like `closes` with shares outstanding (or a
coin's circulating supply), used only by the market_cap indicator.
"""

import numpy as np
import pandas as pd


def _key(ind):
    return (ind["kind"], ind.get("window"), ind.get("value"), ind.get("scale"))


def compute(ind, closes, periods_per_year, cache=None, shares=None):
    """Return a DataFrame shaped like `closes` with the indicator's values (NaN until warmed up)."""
    if cache is not None and _key(ind) in cache:
        return cache[_key(ind)]
    kind, w = ind["kind"], ind.get("window")
    if kind == "price":
        out = closes
    elif kind == "const":
        out = pd.DataFrame(float(ind["value"]), index=closes.index, columns=closes.columns)
    elif kind == "sma":
        out = closes.rolling(w, min_periods=w).mean()
    elif kind == "ema":
        out = closes.ewm(span=w, adjust=False, min_periods=w).mean()
    elif kind == "rsi":
        out = rsi(closes, w)
    elif kind == "return":
        out = closes / closes.shift(w) - 1
    elif kind == "volatility":
        out = closes.pct_change(fill_method=None).rolling(w, min_periods=w).std() * np.sqrt(periods_per_year)
    elif kind == "high":
        out = closes.rolling(w, min_periods=w).max()
    elif kind == "low":
        out = closes.rolling(w, min_periods=w).min()
    elif kind == "drawdown":
        out = closes / closes.rolling(w, min_periods=1).max() - 1
    elif kind == "market_cap":
        if shares is None or shares.empty:
            out = closes * np.nan
        else:
            # Share counts are reported on their own dates (often not trading days): carry each
            # value forward to every later price date.
            cols = shares.reindex(columns=closes.columns)
            aligned = cols.reindex(cols.index.union(closes.index)).sort_index().ffill().reindex(closes.index)
            out = closes * aligned
    else:  # validated earlier, so this is a programming error
        raise ValueError(f"Unknown indicator {kind}")
    if ind.get("scale"):
        out = out * float(ind["scale"])
    if cache is not None:
        cache[_key(ind)] = out
    return out


def rsi(closes, window):
    """Wilder's RSI."""
    delta = closes.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    # No losses at all in the window: RSI is 100.
    return out.where(~(loss == 0) | gain.isna(), 100.0)


def evaluate_rule(rule, closes, periods_per_year, cache, shares=None):
    left = compute(rule["left"], closes, periods_per_year, cache, shares)
    right = compute(rule["right"], closes, periods_per_year, cache, shares)
    op = rule["op"]
    valid = left.notna() & right.notna()
    if op == "gt":
        out = left > right
    elif op == "lt":
        out = left < right
    elif op == "gte":
        out = left >= right
    elif op == "lte":
        out = left <= right
    elif op in ("crosses_above", "crosses_below"):
        prev_l, prev_r = left.shift(1), right.shift(1)
        valid &= prev_l.notna() & prev_r.notna()
        if op == "crosses_above":
            out = (left > right) & (prev_l <= prev_r)
        else:
            out = (left < right) & (prev_l >= prev_r)
    else:
        raise ValueError(f"Unknown op {op}")
    return out & valid


def evaluate_group(group, closes, periods_per_year, cache=None, shares=None):
    """Boolean DataFrame: True where the group's rules hold. None group -> None."""
    if not group:
        return None
    cache = {} if cache is None else cache
    results = [evaluate_rule(r, closes, periods_per_year, cache, shares) for r in group["rules"]]
    combined = results[0]
    for r in results[1:]:
        combined = (combined & r) if group["combine"] == "all" else (combined | r)
    return combined
