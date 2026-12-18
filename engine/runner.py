"""Turn price data + a spec into what the app stores: backtest results,
today's recommendation, and paper-portfolio trades."""

import math

import pandas as pd

from .simulate import downsample, metrics, next_rebalance_date, rebalance_to, simulate
from .spec import MARKETS, benchmark_for, uses_market_cap

INITIAL_CAPITAL = 10000.0
WEIGHT_CHANGE_TO_REPORT = 0.005


class StrategyDataError(ValueError):
    pass


def run_strategy(spec, closes_all, benchmark_closes=None, today=None, shares=None):
    """Backtest `spec` and build today's recommendation.

    `closes_all` may hold more tickers than the strategy uses. `shares` is
    an optional shares-outstanding table for the market_cap indicator; its
    attrs["current_only"] lists tickers that only have today's share count.
    Returns a dict ready to be stored (plus `decisions`, `prices` and
    `last_date` for paper trading).
    """
    today = pd.Timestamp(today) if today is not None else pd.Timestamp.today().normalize()
    universe = spec["universe"]
    have = [t for t in universe if t in closes_all.columns and closes_all[t].notna().any()]
    missing = [t for t in universe if t not in have]
    if not have:
        raise StrategyDataError(f"No price data for {', '.join(universe)}. Check the tickers.")
    warnings = []
    if missing:
        warnings.append(f"No price data for {', '.join(missing)}, so they were left out.")

    closes = closes_all[have].dropna(how="all")
    if uses_market_cap(spec):
        known = [] if shares is None else [t for t in have if t in shares.columns and shares[t].notna().any()]
        no_shares = [t for t in have if t not in known]
        if not known:
            raise StrategyDataError("Could not get share counts, so market cap can't be calculated right now.")
        if no_shares:
            warnings.append(f"No share count for {', '.join(no_shares)}, so they can't be ranked by market cap.")
        current_only = [t for t in known if t in (shares.attrs.get("current_only") or [])]
        if current_only:
            warnings.append(
                f"No share-count history for {', '.join(current_only)}: market cap uses today's share count "
                "for the whole backtest, so past share issues and buybacks are missed.")
    start = today - pd.DateOffset(years=spec["backtest_years"])
    first_data = closes.apply(lambda s: s.first_valid_index()).min()
    if first_data > start:
        start = first_data
    sim = simulate(spec, closes, benchmark=benchmark_closes, start=start, initial_capital=INITIAL_CAPITAL,
                   shares=shares)
    warnings += sim.warnings
    if sim.equity.index[0] > pd.Timestamp(today) - pd.DateOffset(years=spec["backtest_years"]) + pd.Timedelta(days=10):
        warnings.append(f"Price history only starts {sim.equity.index[0].date()}, so the backtest is shorter than asked.")

    ppy = MARKETS[spec["market"]]["periods_per_year"]
    result = {
        "metrics": metrics(sim.equity, ppy, sim.exposure, sim.trades),
        "equity_curve": downsample(sim.equity),
        "benchmark_symbol": benchmark_for(spec),
        "benchmark_metrics": None,
        "benchmark_curve": None,
        "backtest_start": sim.equity.index[0].strftime("%Y-%m-%d"),
        "backtest_end": sim.equity.index[-1].strftime("%Y-%m-%d"),
        "warnings": warnings,
        "recent_trades": [dict(t, quantity=round(t["quantity"], 6), price=round(t["price"], 4),
                               value=round(t["value"], 2), fee=round(t["fee"], 2)) for t in sim.trades[-30:]],
    }
    if benchmark_closes is not None and not benchmark_closes.dropna().empty:
        b = benchmark_closes.reindex(sim.equity.index).ffill().dropna()
        if len(b) > 1:
            b = b / b.iloc[0] * INITIAL_CAPITAL
            result["benchmark_metrics"] = metrics(b, ppy)
            result["benchmark_curve"] = downsample(b)

    last_date = closes.index[-1]
    prices = {t: float(v) for t, v in closes.ffill().iloc[-1].items() if not pd.isna(v)}
    result["recommendation"] = build_recommendation(spec, sim, last_date, prices)
    result["decisions"] = sim.decisions
    result["prices"] = prices
    result["last_date"] = last_date
    return result


def build_recommendation(spec, sim, last_date, prices):
    decision_date, target = sim.decisions[-1]
    trade_today = decision_date == last_date
    previous = sim.decisions[-2][1] if trade_today and len(sim.decisions) > 1 else (target if not trade_today else {})

    changes = []
    for t in sorted(set(previous) | set(target)):
        before, after = previous.get(t, 0.0), target.get(t, 0.0)
        if before == 0 and after > 0:
            action = "buy"
        elif before > 0 and after == 0:
            action = "sell"
        elif abs(after - before) >= WEIGHT_CHANGE_TO_REPORT:
            action = "increase" if after > before else "decrease"
        else:
            continue
        changes.append({"ticker": t, "action": action, "from": round(before, 4), "to": round(after, 4)})

    targets = sorted(
        ({"ticker": t, "weight": round(w, 4), "price": round(prices.get(t, float("nan")), 4)} for t, w in target.items()),
        key=lambda x: -x["weight"],
    )
    cash_weight = round(max(0.0, 1 - sum(target.values())), 4)
    next_check = next_rebalance_date(last_date, spec["rebalance"]).strftime("%Y-%m-%d")

    if trade_today and changes:
        parts = []
        buys = [c["ticker"] for c in changes if c["action"] == "buy"]
        sells = [c["ticker"] for c in changes if c["action"] == "sell"]
        if buys:
            parts.append("buy " + ", ".join(buys))
        if sells:
            parts.append("sell " + ", ".join(sells))
        resized = [c["ticker"] for c in changes if c["action"] in ("increase", "decrease")]
        if resized:
            parts.append("resize " + ", ".join(resized))
        summary = "Trade today: " + "; ".join(parts) + "."
        action = "trade"
    elif trade_today and target:
        summary = "Rebalance day: top up or trim positions back to the target weights."
        action = "rebalance"
    elif not target:
        summary = "Stay in cash. No asset meets the rules right now."
        action = "cash" if not trade_today else "trade"
    else:
        summary = "Hold. No trades needed today."
        action = "hold"

    return {
        "as_of": last_date.strftime("%Y-%m-%d"),
        "action": action,
        "is_rebalance_day": bool(trade_today),
        "summary": summary,
        "targets": targets,
        "cash_weight": cash_weight,
        "changes": changes,
        "next_rebalance": next_check,
    }


# --------------------------------------------------------------------------- #
# Paper portfolios
# --------------------------------------------------------------------------- #

def paper_step(portfolio, run, fx):
    """Advance one paper portfolio using a strategy run.

    The portfolio follows the most recent decision that has had a later close
    to fill at (the same next-close timing as the backtest). Each decision is
    executed once. Returns (updates, trades, snapshot) or None when there is
    nothing to do yet.
    """
    last_date = run["last_date"]
    usable = [(d, t) for d, t in run["decisions"] if d < last_date]
    market = portfolio["market"]
    prices = {t: p * fx for t, p in run["prices"].items()}
    positions = {h["ticker"]: float(h["quantity"]) for h in (portfolio.get("holdings") or [])}
    # Keep valuing positions the strategy no longer trades at their last known price.
    for h in portfolio.get("holdings") or []:
        if h["ticker"] not in prices and h.get("price"):
            prices[h["ticker"]] = float(h["price"])
    cash = float(portfolio["cash"])

    trades = []
    signal = None
    if usable:
        signal_date, target = usable[-1]
        signal = signal_date.strftime("%Y-%m-%d")
        if signal != (portfolio.get("last_signal_date") or ""):
            fee_pct = float(portfolio.get("fee_pct") or 0) if portfolio.get("fees_enabled") else 0.0
            fee_min = float(portfolio.get("fee_min") or 0) if portfolio.get("fees_enabled") else 0.0
            positions, cash, trades = rebalance_to(
                positions, cash, prices, target, fee_pct=fee_pct, fee_min=fee_min,
                whole_units=market != "crypto" and portfolio.get("whole_shares", True),
            )
    elif portfolio.get("last_signal_date") is None:
        return None

    holdings = []
    invested = 0.0
    for t, q in sorted(positions.items()):
        p = prices.get(t)
        value = q * p if p else 0.0
        invested += value
        holdings.append({"ticker": t, "quantity": round(q, 8), "price": round(p, 6) if p else None,
                         "value": round(value, 2)})
    value = cash + invested
    date = last_date.strftime("%Y-%m-%d")
    updates = {
        "cash": round(cash, 2),
        "holdings": holdings,
        "value": round(value, 2),
        "last_signal_date": signal or portfolio.get("last_signal_date"),
        "valued_at": date,
        "fx_rate": fx,
        "status": "active",
    }
    trade_rows = [{
        "trade_date": date, "ticker": t["ticker"], "side": t["side"],
        "quantity": round(t["quantity"], 8), "price": round(t["price"], 6),
        "value": round(t["value"], 2), "fee": round(t["fee"], 2),
    } for t in trades]
    snapshot = {"date": date, "value": round(value, 2), "cash": round(cash, 2)}
    if any(math.isnan(x) for x in (value, cash)):
        raise ValueError("Paper portfolio value is not a number")
    return updates, trade_rows, snapshot
