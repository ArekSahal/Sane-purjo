"""No-code strategy templates for the web strategy builder.

Each template turns a set of user-chosen parameters into a strategy function with
the signature the backtester expects:

    strategy(current_date, get_market_data, get_portfolio_data) -> list[Order]

All templates work by computing *target weights* (fraction of total portfolio
value per asset) and then trading towards them with `orders_to_target_weights`.
`run_strategy_backtest` runs a template and a buy-and-hold benchmark through the
existing `Backtest` class and returns comparable metrics.
"""

from datetime import datetime

import numpy as np
import pandas as pd
from dateutil.relativedelta import relativedelta

from backtesting import Backtest, Market, Order, Strategy, YFinanceProvider

# Trades smaller than this share of the portfolio are skipped to avoid churning
# on tiny drifts. GUESS: 0.5% felt like a sensible default.
MIN_TRADE_FRACTION = 0.005

REBALANCE_FREQUENCIES = {
    "weekly": relativedelta(weeks=1),
    "monthly": relativedelta(months=1),
    "quarterly": relativedelta(months=3),
    "yearly": relativedelta(years=1),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _latest_closes(market_data, tickers):
    """Map ticker -> (exchange, latest close) from the get_market_data() result."""
    prices = {}
    for exchange, df in market_data.items():
        if not isinstance(df.columns, pd.MultiIndex) or df.empty:
            continue
        available = set(df.columns.get_level_values(0))
        for ticker in tickers:
            if ticker in prices or ticker not in available:
                continue
            close = df[ticker]["Close"].dropna()
            if not close.empty and close.iloc[-1] > 0:
                prices[ticker] = (exchange, float(close.iloc[-1]))
    return prices


def _close_history(market_data, ticker):
    for df in market_data.values():
        if isinstance(df.columns, pd.MultiIndex) and ticker in df.columns.get_level_values(0):
            return df[ticker]["Close"].dropna()
    return pd.Series(dtype=float)


def orders_to_target_weights(current_date, market_data, portfolio_data, target_weights):
    """Create the sell and buy orders that move the portfolio to `target_weights`.

    Weights are fractions of total portfolio value and should sum to <= 1; the rest
    stays in cash. Sells come first so their proceeds can fund the buys, and buys
    are scaled down if the cash would not cover them (the Portfolio rejects buys it
    can't afford).
    """
    holdings = {h["ticker"]: h["amount"] for h in portfolio_data}
    cash = holdings.pop("cash", 0.0)

    tickers = set(holdings) | set(target_weights)
    prices = _latest_closes(market_data, tickers)

    total_value = cash + sum(amount * prices[t][1] for t, amount in holdings.items() if t in prices)
    if total_value <= 0:
        return []

    sells, buys = [], []
    for ticker in sorted(tickers):
        if ticker not in prices:
            continue  # no price yet (e.g. before listing); leave it alone
        exchange, price = prices[ticker]
        current_value = holdings.get(ticker, 0.0) * price
        target_value = target_weights.get(ticker, 0.0) * total_value
        diff = target_value - current_value
        if abs(diff) < MIN_TRADE_FRACTION * total_value and target_value > 0:
            continue
        if diff < 0:
            # Sell everything when the target is zero so no dust is left behind.
            amount = holdings[ticker] if target_value == 0 else min(-diff / price, holdings[ticker])
            if amount > 0:
                sells.append(Order(exchange, ticker, "sell", amount, current_date))
        elif diff > 0:
            buys.append((exchange, ticker, diff / price, price))

    cash_after_sells = cash + sum(o.amount * prices[o.ticker][1] for o in sells)
    buy_cost = sum(amount * price for _, _, amount, price in buys)
    scale = 1.0
    if buy_cost > cash_after_sells:
        scale = cash_after_sells / buy_cost * (1 - 1e-9)

    buy_orders = [
        Order(exchange, ticker, "buy", amount * scale, current_date)
        for exchange, ticker, amount, _ in buys
        if amount * scale > 0
    ]
    return sells + buy_orders


def _equal_weights(tickers):
    return {t: 1.0 / len(tickers) for t in tickers} if tickers else {}


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def make_buy_and_hold(assets, weights=None):
    """Buy the assets once (equal weight unless given) and never trade again."""
    target = dict(weights) if weights else _equal_weights(assets)
    state = {"invested": set()}

    def buy_and_hold(current_date, get_market_data, get_portfolio_data):
        market_data = get_market_data(current_date)
        prices = _latest_closes(market_data, target)
        # Invest each asset the first day it has a price, using its share of the
        # starting capital that is still in cash.
        new = [t for t in target if t in prices and t not in state["invested"]]
        if not new:
            return []
        portfolio = get_portfolio_data()
        cash = next(h["amount"] for h in portfolio if h["ticker"] == "cash")
        remaining_weight = sum(w for t, w in target.items() if t not in state["invested"])
        orders = []
        for t in new:
            exchange, price = prices[t]
            share = target[t] / remaining_weight if remaining_weight else 0
            amount = cash * share / price * (1 - 1e-9)
            if amount > 0:
                orders.append(Order(exchange, t, "buy", amount, current_date))
            state["invested"].add(t)
        return orders

    return buy_and_hold


def make_ma_crossover(assets, short_window=50, long_window=200):
    """Hold an asset while its short moving average is above its long one.

    The portfolio is split equally between all chosen assets; an asset's slice
    sits in cash while its short MA is below its long MA.
    GUESS: we act on the *state* (short above long) rather than only on the day
    of the cross, so a backtest that starts mid-trend is invested straight away.
    """
    short_window, long_window = int(short_window), int(long_window)
    if short_window >= long_window:
        raise ValueError("The short window must be shorter than the long window.")
    slice_weight = 1.0 / len(assets)
    state = {"signals": None}

    def ma_crossover(current_date, get_market_data, get_portfolio_data):
        market_data = get_market_data(current_date)
        signals = {}
        for t in assets:
            close = _close_history(market_data, t)
            if len(close) < long_window:
                signals[t] = False  # not enough history yet
                continue
            short_ma = close.iloc[-short_window:].mean()
            long_ma = close.iloc[-long_window:].mean()
            signals[t] = bool(short_ma > long_ma)
        # Only trade when a signal flips (or on the first day).
        if signals == state["signals"]:
            return []
        state["signals"] = signals
        target = {t: slice_weight for t, on in signals.items() if on}
        return orders_to_target_weights(current_date, market_data, get_portfolio_data(), target)

    return ma_crossover


def make_periodic_rebalance(assets, weights=None, frequency="monthly"):
    """Keep fixed target weights, rebalancing back to them on a schedule."""
    if frequency not in REBALANCE_FREQUENCIES:
        raise ValueError(f"Unknown frequency {frequency!r}.")
    target = _normalise(weights) if weights else _equal_weights(assets)
    step = REBALANCE_FREQUENCIES[frequency]
    state = {"next": None}

    def periodic_rebalance(current_date, get_market_data, get_portfolio_data):
        if state["next"] is not None and current_date < state["next"]:
            return []
        market_data = get_market_data(current_date)
        if len(_latest_closes(market_data, target)) < len(target):
            return []  # wait until every asset has a price
        state["next"] = current_date + step
        return orders_to_target_weights(current_date, market_data, get_portfolio_data(), target)

    return periodic_rebalance


def make_market_cap_weighting(assets, top_n=None, frequency="monthly", lookback_days=30):
    """Weight assets by size, rebalancing on a schedule; optionally keep only the top N.

    GUESS: the data providers have no real market cap. The backtester's
    "MarketCap" column is Volume x Close (traded value), so this template weights
    by *average daily traded value* over `lookback_days` as a stand-in for size.
    """
    if frequency not in REBALANCE_FREQUENCIES:
        raise ValueError(f"Unknown frequency {frequency!r}.")
    top_n = int(top_n) if top_n else len(assets)
    lookback_days = int(lookback_days)
    step = REBALANCE_FREQUENCIES[frequency]
    state = {"next": None}

    def market_cap_weighting(current_date, get_market_data, get_portfolio_data):
        if state["next"] is not None and current_date < state["next"]:
            return []
        market_data = get_market_data(current_date)
        sizes = {}
        for df in market_data.values():
            if not isinstance(df.columns, pd.MultiIndex):
                continue
            for t in assets:
                if t in sizes or (t, "MarketCap") not in df.columns:
                    continue
                cap = df[t]["MarketCap"].dropna().iloc[-lookback_days:]
                cap = cap[cap > 0]
                if not cap.empty:
                    sizes[t] = float(cap.mean())
        if not sizes:
            return []
        top = dict(sorted(sizes.items(), key=lambda kv: kv[1], reverse=True)[:top_n])
        target = _normalise(top)
        state["next"] = current_date + step
        return orders_to_target_weights(current_date, market_data, get_portfolio_data(), target)

    return market_cap_weighting


def _normalise(weights):
    weights = {t: float(w) for t, w in weights.items() if float(w) > 0}
    total = sum(weights.values())
    if total <= 0:
        raise ValueError("Weights must add up to more than zero.")
    return {t: w / total for t, w in weights.items()}


# Parameter specs drive the web form. "default" values are GUESSES at sensible starting points.
TEMPLATES = {
    "ma_crossover": {
        "name": "Moving-average crossover",
        "description": "Hold each asset while its short moving average is above its long one; "
                       "otherwise keep that asset's share in cash.",
        "factory": make_ma_crossover,
        "params": [
            {"key": "short_window", "label": "Short window (days)", "type": "int", "default": 50, "min": 2},
            {"key": "long_window", "label": "Long window (days)", "type": "int", "default": 200, "min": 3},
        ],
    },
    "periodic_rebalance": {
        "name": "Periodic rebalancing",
        "description": "Keep fixed target weights and trade back to them on a schedule.",
        "factory": make_periodic_rebalance,
        "params": [
            {"key": "frequency", "label": "Rebalance every", "type": "choice",
             "choices": list(REBALANCE_FREQUENCIES), "default": "monthly"},
            {"key": "weights", "label": "Target weights (%)", "type": "weights", "default": None},
        ],
    },
    "market_cap_weighting": {
        "name": "Market-cap weighting",
        "description": "Weight assets by size and rebalance on a schedule. Size is approximated "
                       "by average daily traded value, since the data has no real market cap.",
        "factory": make_market_cap_weighting,
        "params": [
            {"key": "top_n", "label": "Keep only the largest N (blank = all)", "type": "int", "default": None, "min": 1},
            {"key": "frequency", "label": "Rebalance every", "type": "choice",
             "choices": list(REBALANCE_FREQUENCIES), "default": "monthly"},
            {"key": "lookback_days", "label": "Size lookback (days)", "type": "int", "default": 30, "min": 1},
        ],
    },
}


def lookback_days_needed(template_key, params):
    """Calendar days of price history to download before the start date."""
    if template_key == "ma_crossover":
        # Trading days -> calendar days, with margin for holidays.
        return int(int(params.get("long_window") or 200) * 1.6) + 10
    if template_key == "market_cap_weighting":
        return int(int(params.get("lookback_days") or 30) * 1.6) + 10
    return 10


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def compute_metrics(values, periods_per_year=365):
    """Total return, annualised return, max drawdown and Sharpe ratio of an equity curve.

    The backtester records a value for every calendar day, so returns are
    annualised with 365 periods. GUESS: Sharpe uses a 0% risk-free rate.
    """
    values = pd.Series(values, dtype=float).dropna()
    if len(values) < 2 or values.iloc[0] <= 0:
        return {"total_return": None, "annual_return": None, "max_drawdown": None,
                "sharpe": None, "volatility": None, "final_value": None}
    daily = values.pct_change().dropna()
    total_return = values.iloc[-1] / values.iloc[0] - 1
    years = (values.index[-1] - values.index[0]).days / 365.25
    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 and total_return > -1 else None
    drawdown = values / values.cummax() - 1
    std = daily.std()
    sharpe = float(daily.mean() / std * np.sqrt(periods_per_year)) if std and std > 0 else None
    return {
        "total_return": float(total_return),
        "annual_return": float(annual_return) if annual_return is not None else None,
        "max_drawdown": float(drawdown.min()),
        "sharpe": sharpe,
        "volatility": float(std * np.sqrt(periods_per_year)) if std == std else None,
        "final_value": float(values.iloc[-1]),
    }


# ---------------------------------------------------------------------------
# Running a template
# ---------------------------------------------------------------------------

def build_strategy_function(template_key, assets, params):
    if template_key not in TEMPLATES:
        raise ValueError(f"Unknown template {template_key!r}.")
    params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    return TEMPLATES[template_key]["factory"](assets, **params)


def run_strategy_backtest(template_key, assets, params, start_date, end_date,
                          initial_capital=10000, provider_factory=None):
    """Run a template and an equal-weight buy-and-hold benchmark over the same data.

    `provider_factory(tickers, start_date, end_date)` returns the data provider;
    it defaults to Yahoo Finance and can be swapped (e.g. for tests).
    Returns a dict with metrics and equity curves for both.
    """
    assets = [a.strip().upper() for a in assets if a and a.strip()]
    assets = list(dict.fromkeys(assets))
    if not assets:
        raise ValueError("Pick at least one asset.")
    start = datetime.strptime(start_date, "%Y-%m-%d")
    end = datetime.strptime(end_date, "%Y-%m-%d")
    if end <= start:
        raise ValueError("The end date must be after the start date.")

    strategy_fn = build_strategy_function(template_key, assets, params)
    weights = (params or {}).get("weights")
    benchmark_fn = make_buy_and_hold(assets)

    data_start = (start - relativedelta(days=lookback_days_needed(template_key, params or {}))).strftime("%Y-%m-%d")
    # Providers treat end as exclusive, so ask for one extra day.
    data_end = (end + relativedelta(days=1)).strftime("%Y-%m-%d")
    factory = provider_factory or (lambda tickers, s, e: YFinanceProvider(tickers=tickers, start_date=s, end_date=e))
    providers = {"yfinance": factory(assets, data_start, data_end)}

    market = Market(providers)  # download once, share between both runs
    _check_data(market, assets)

    results = {}
    for label, fn in (("strategy", strategy_fn), ("benchmark", benchmark_fn)):
        backtest = Backtest(
            Strategy(providers=providers, strategy_function=fn),
            start_date=start_date, end_date=end_date,
            insert_db=False, plot=False, market=market,
            initial_capital=initial_capital, show_progress=False,
        )
        backtest.run()
        values = backtest.portfolio_values
        trades = []
        for o in backtest.orders_h:
            if o.accepted != "Y":
                continue
            # Fills use the last close on or before the order date (Order.price is 0 on
            # non-trading days), so report that price.
            price = float(market.get_data_until(o.date, "yfinance")[o.ticker]["Close"].iloc[-1])
            trades.append({"date": o.date.strftime("%Y-%m-%d"), "ticker": o.ticker, "side": o.type_of_order,
                           "amount": float(o.amount), "price": price, "value": float(o.amount) * price})
        results[label] = {
            "metrics": compute_metrics(values),
            "equity_curve": [{"date": d.strftime("%Y-%m-%d"), "value": float(v)}
                             for d, v in values.dropna().items()],
            "trades": trades,
        }

    return {
        "template": template_key,
        "assets": assets,
        "params": params,
        "weights_used": weights,
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": initial_capital,
        **results,
    }


def _check_data(market, assets):
    df = market.market_data.get("yfinance")
    if df is None or df.empty:
        raise ValueError("No price data came back for these assets and dates.")
    have = set(df.columns.get_level_values(0)) if isinstance(df.columns, pd.MultiIndex) else set()
    missing = [a for a in assets if a not in have or df[a]["Close"].dropna().empty]
    if missing:
        raise ValueError(f"No price data for: {', '.join(missing)}. Check the ticker symbols.")
