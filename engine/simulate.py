"""Run a strategy spec over price history.

Timing (the same in backtests, daily recommendations and paper trading):
signals are computed from the close of a rebalance day and the trades fill at
the close of the next trading day. That avoids trading on a price you could
not have known when deciding.

Rebalance days are the first trading day of each period (every day for
"daily"). Between rebalance days positions drift with the market.
"""

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .indicators import compute, evaluate_group
from .spec import MARKETS

MIN_TRADE_FRACTION = 0.005  # skip trades smaller than 0.5% of the portfolio
INVERSE_VOL_WINDOW = 63      # about three months of trading days


# --------------------------------------------------------------------------- #
# Trading towards target weights (shared by backtests and paper portfolios)
# --------------------------------------------------------------------------- #

def trade_fee(value, fee_pct=0.0, fee_min=0.0):
    if not fee_pct and not fee_min:
        return 0.0
    return max(float(fee_min or 0), float(fee_pct or 0) / 100 * abs(value))


def rebalance_to(positions, cash, prices, target, fee_pct=0.0, fee_min=0.0,
                 whole_units=False, min_trade_fraction=MIN_TRADE_FRACTION):
    """Trade `positions` (ticker -> quantity) towards `target` (ticker -> weight).

    `prices` are in the account currency. Sells run first so they can fund buys;
    buys are scaled down when cash would not cover them, so cash never goes
    negative. Returns (positions, cash, trades).
    """
    positions = {t: q for t, q in positions.items() if q}
    total = cash + sum(q * prices[t] for t, q in positions.items() if t in prices)
    if total <= 0:
        return positions, cash, []

    sells, buys = [], []
    for t in sorted(set(positions) | {t for t, w in target.items() if w > 0}):
        price = prices.get(t)
        if not price or price <= 0 or (isinstance(price, float) and math.isnan(price)):
            continue
        held = positions.get(t, 0.0)
        goal = target.get(t, 0.0) * total
        diff = goal - held * price
        if goal <= 0 and held > 0:
            sells.append((t, held, price))
            continue
        if abs(diff) < min_trade_fraction * total:
            continue
        qty = abs(diff) / price
        if whole_units:
            qty = math.floor(qty + 1e-9)
        if qty <= 0:
            continue
        if diff < 0:
            sells.append((t, min(qty, held), price))
        else:
            buys.append((t, qty, price))

    trades = []
    for t, qty, price in sells:
        value = qty * price
        fee = trade_fee(value, fee_pct, fee_min)
        cash += value - fee
        positions[t] = positions.get(t, 0.0) - qty
        if positions[t] <= 1e-12:
            positions.pop(t)
        trades.append({"ticker": t, "side": "sell", "quantity": qty, "price": price, "value": value, "fee": fee})

    need = sum(q * p + trade_fee(q * p, fee_pct, fee_min) for _, q, p in buys)
    scale = 1.0 if need <= cash or need <= 0 else max(cash, 0) / need * 0.9999
    for t, qty, price in buys:
        qty = qty * scale
        if whole_units:
            qty = math.floor(qty + 1e-9)
        if qty <= 0:
            continue
        value = qty * price
        fee = trade_fee(value, fee_pct, fee_min)
        if value + fee > cash + 1e-9:
            # Rounding or a minimum fee pushed this over: buy what still fits.
            affordable = (cash - trade_fee(cash, fee_pct, fee_min)) / price
            qty = math.floor(affordable) if whole_units else affordable * 0.9999
            if qty <= 0:
                continue
            value = qty * price
            fee = trade_fee(value, fee_pct, fee_min)
        cash -= value + fee
        positions[t] = positions.get(t, 0.0) + qty
        trades.append({"ticker": t, "side": "buy", "quantity": qty, "price": price, "value": value, "fee": fee})
    return positions, cash, trades


# --------------------------------------------------------------------------- #
# Strategy simulation
# --------------------------------------------------------------------------- #

def rebalance_flags(index, frequency):
    """True on the first trading day of each period."""
    if frequency == "daily" or len(index) == 0:
        return pd.Series(True, index=index)
    code = {"weekly": "W", "monthly": "M", "quarterly": "Q"}[frequency]
    periods = pd.Series(index.to_period(code), index=index)
    flags = periods != periods.shift(1)
    flags.iloc[0] = True
    return flags


def next_rebalance_date(last_date, frequency):
    """Calendar estimate of the next rebalance (signal) day after `last_date`."""
    d = pd.Timestamp(last_date)
    if frequency == "daily":
        return d + pd.Timedelta(days=1)
    if frequency == "weekly":
        return d + pd.Timedelta(days=7 - d.weekday())
    if frequency == "monthly":
        return (d + pd.offsets.MonthBegin(1)).normalize()
    return (d + pd.offsets.QuarterBegin(1, startingMonth=1)).normalize()


@dataclass
class SimulationResult:
    equity: pd.Series
    decisions: list           # [(Timestamp signal date, {ticker: weight})]
    trades: list              # backtest trades with dates
    exposure: pd.Series       # invested share of the portfolio per day
    rebalance_flags: pd.Series
    warnings: list = field(default_factory=list)


def target_weights(spec, i, dates, closes, px, entry, exit_, regime, rank, vol, held):
    """Weights the strategy wants after the close of day i."""
    row = px.iloc[i]
    candidates = [t for t in closes.columns if not pd.isna(row[t]) and row[t] > 0]

    eligible = []
    for t in candidates:
        if exit_ is not None and t in held:
            keep = not bool(exit_.iat[i, exit_.columns.get_loc(t)])
        elif entry is not None:
            keep = bool(entry.iat[i, entry.columns.get_loc(t)])
        else:
            keep = True
        if keep:
            eligible.append(t)

    if regime is not None and not bool(regime.iloc[i]):
        eligible = []

    if spec.get("ranking") and eligible:
        r = spec["ranking"]
        scores = {t: rank.iat[i, rank.columns.get_loc(t)] for t in eligible}
        scores = {t: s for t, s in scores.items() if not pd.isna(s)}
        ordered = sorted(scores, key=lambda t: scores[t], reverse=r["order"] == "desc")
        eligible = ordered[: r["top_n"]] if r.get("top_n") else ordered

    if not eligible:
        return {}

    if spec["weighting"] == "fixed":
        fixed = {f["ticker"]: f["weight"] for f in spec["fixed_weights"]}
        weights = {t: fixed.get(t, 0.0) for t in eligible}
    elif spec["weighting"] == "inverse_volatility":
        inv = {}
        for t in eligible:
            v = vol.iat[i, vol.columns.get_loc(t)]
            if not pd.isna(v) and v > 0:
                inv[t] = 1 / v
        if not inv:  # not enough history yet: fall back to equal
            inv = {t: 1.0 for t in eligible}
        s = sum(inv.values())
        weights = {t: x / s for t, x in inv.items()}
    else:
        weights = {t: 1 / len(eligible) for t in eligible}

    cap = spec.get("max_position_weight")
    if cap:
        weights = {t: min(w, cap) for t, w in weights.items()}
    invest = 1 - (spec.get("cash_buffer") or 0)
    weights = {t: w * invest for t, w in weights.items() if w > 0}
    return {t: round(w, 6) for t, w in weights.items()}


def simulate(spec, closes, benchmark=None, start=None, initial_capital=10000.0, shares=None):
    """Backtest `spec` on `closes` (DataFrame dates x tickers, market currency).

    `benchmark` is an optional close Series used by the regime filter.
    `shares` is an optional shares-outstanding table for the market_cap indicator.
    Trading starts on the first date >= `start` (default: first date).
    """
    ppy = MARKETS[spec["market"]]["periods_per_year"]
    closes = closes.sort_index()
    px = closes.ffill()
    dates = closes.index
    cache = {}
    entry = evaluate_group(spec.get("entry"), px, ppy, cache, shares)
    exit_ = evaluate_group(spec.get("exit"), px, ppy, cache, shares)
    regime = None
    warnings = []
    if spec.get("regime"):
        if benchmark is None or benchmark.dropna().empty:
            warnings.append("No benchmark prices, so the market filter was ignored.")
        else:
            b = benchmark.reindex(dates).ffill().to_frame("benchmark")
            regime = evaluate_group(spec["regime"], b, ppy, {})["benchmark"]
    rank = compute(spec["ranking"]["by"], px, ppy, cache, shares) if spec.get("ranking") else None
    vol = compute({"kind": "volatility", "window": INVERSE_VOL_WINDOW}, px, ppy, {}) \
        if spec["weighting"] == "inverse_volatility" else None

    flags = rebalance_flags(dates, spec["rebalance"])
    start_i = 0 if start is None else int(dates.searchsorted(pd.Timestamp(start)))
    if start_i >= len(dates):
        raise ValueError("There is no price data in the backtest period.")
    flags.iloc[start_i] = True  # always decide on the first day

    cost = spec.get("cost_pct") or 0.0
    positions, cash = {}, float(initial_capital)
    current, pending = {}, None
    decisions, trades, values, exposure = [], [], [], []

    for i in range(start_i, len(dates)):
        row = px.iloc[i]
        prices = {t: float(row[t]) for t in closes.columns if not pd.isna(row[t])}
        if pending is not None:
            positions, cash, done = rebalance_to(positions, cash, prices, pending, fee_pct=cost)
            for tr in done:
                trades.append({"date": dates[i].strftime("%Y-%m-%d"), **tr})
            pending = None
        invested = sum(q * prices.get(t, 0) for t, q in positions.items())
        value = cash + invested
        values.append(value)
        exposure.append(invested / value if value > 0 else 0)
        if flags.iloc[i]:
            target = target_weights(spec, i, dates, closes, px, entry, exit_, regime, rank, vol,
                                    held={t for t, w in current.items() if w > 0})
            decisions.append((dates[i], target))
            current = target
            pending = target

    index = dates[start_i:]
    return SimulationResult(
        equity=pd.Series(values, index=index),
        decisions=decisions,
        trades=trades,
        exposure=pd.Series(exposure, index=index),
        rebalance_flags=flags.iloc[start_i:],
        warnings=warnings,
    )


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #

def metrics(equity, periods_per_year, exposure=None, trades=None):
    """Total/annual return, max drawdown, volatility and Sharpe (0% risk-free rate)."""
    v = pd.Series(equity, dtype=float).dropna()
    empty = {"total_return": None, "annual_return": None, "max_drawdown": None, "volatility": None,
             "sharpe": None, "final_value": None, "years": None, "exposure": None, "trades": None}
    if len(v) < 2 or v.iloc[0] <= 0:
        return empty
    daily = v.pct_change().dropna()
    total = v.iloc[-1] / v.iloc[0] - 1
    years = (v.index[-1] - v.index[0]).days / 365.25
    annual = (1 + total) ** (1 / years) - 1 if years > 0.05 and total > -1 else None
    std = daily.std()
    out = {
        "total_return": float(total),
        "annual_return": float(annual) if annual is not None else None,
        "max_drawdown": float((v / v.cummax() - 1).min()),
        "volatility": float(std * np.sqrt(periods_per_year)) if std == std else None,
        "sharpe": float(daily.mean() / std * np.sqrt(periods_per_year)) if std and std > 0 else None,
        "final_value": float(v.iloc[-1]),
        "years": round(years, 2),
        "exposure": float(pd.Series(exposure).mean()) if exposure is not None and len(exposure) else None,
        "trades": len(trades) if trades is not None else None,
    }
    return out


def downsample(series, max_points=260):
    """Shrink an equity curve for storage and charts, keeping the first and last points."""
    s = series.dropna()
    if len(s) <= max_points:
        picked = s
    else:
        idx = np.unique(np.linspace(0, len(s) - 1, max_points).round().astype(int))
        picked = s.iloc[idx]
    return [{"d": d.strftime("%Y-%m-%d"), "v": round(float(x), 2)} for d, x in picked.items()]
