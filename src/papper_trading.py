"""Paper trading: run one stored strategy once a day against a simulated portfolio.

What a run does:
  1. Loads the chosen model (strategy code) from Supabase `d_models`.
  2. Loads the paper portfolio from the latest `f_portfolio_value` snapshot with
     backtesting = false. The first run starts from `--starting-cash` in cash.
  3. Downloads recent market data and asks the strategy for orders, the same way
     `model_runner.py` does.
  4. Fills the orders in a simulated `Portfolio` at the latest close price.
  5. Writes the filled orders to `f_portfolio_transaction` and a new snapshot of
     the holdings (cash included) to `f_portfolio_value`, both with
     backtesting = false so they never mix with backtest rows.

NO REAL ORDERS ARE PLACED. Nothing in this file talks to an exchange's trading
API; Binance and Yahoo are only used to read prices.

Usage:
    python papper_trading.py --list
    python papper_trading.py --model largest_market_cap_strategy_mixed_market
    python papper_trading.py --model my_model --dry-run     # print, do not write
"""
import argparse
import hashlib
import math
import os
import sys
from datetime import datetime, timezone

from backtesting import Market, Portfolio, Strategy
from config import get_supabase_client
from DATABASE_API import upsert_portfolio_transaction, upsert_portfolio_value
from model_runner import (
    DEFAULT_BINANCE_TICKERS,
    DEFAULT_YFINANCE_TICKERS,
    build_providers,
    load_strategy_function,
)

# Tag passed to the DATABASE_API helpers. Anything other than 'Backtesting'
# is stored as backtesting = false, and it is part of the row hashes, so paper
# rows can never overwrite backtest rows.
PAPER_TAG = "PaperTrading"

# GUESS: same starting capital as Backtest.run() uses (1000).
DEFAULT_STARTING_CASH = 1000.0
# GUESS: a year of history, so 200-day moving averages have enough data.
DEFAULT_LOOKBACK_DAYS = 365


def model_hash_for(model_name):
    """Same hash DATABASE_API uses for d_models.model_hash."""
    return int(hashlib.sha256(model_name.encode("utf-8")).hexdigest(), 16) % (10 ** 10)


def latest_price(market_data, ticker):
    """Latest non-NaN close for a ticker, searching every exchange. None if not found."""
    for df in market_data.values():
        try:
            closes = df[ticker]["Close"].dropna()
        except (KeyError, TypeError):
            continue
        if len(closes):
            return float(closes.iloc[-1])
    return None


class PaperTrader:
    def __init__(self, supabase_client, model_name, starting_cash=DEFAULT_STARTING_CASH,
                 lookback_days=DEFAULT_LOOKBACK_DAYS, binance_tickers=None, yfinance_tickers=None,
                 providers=None, verbose=True):
        self.supabase = supabase_client
        self.model_name = model_name
        self.model_hash = model_hash_for(model_name)
        self.starting_cash = float(starting_cash)
        self.lookback_days = lookback_days
        self.binance_tickers = binance_tickers
        self.yfinance_tickers = yfinance_tickers
        self.providers = providers  # injectable for tests
        self.verbose = verbose

    def log(self, msg):
        if self.verbose:
            print(msg)

    # ---------- database reads ----------
    def load_model_code(self):
        res = self.supabase.table("d_models").select("*").eq("model_name", self.model_name).execute()
        if not res.data:
            raise ValueError(f"Model '{self.model_name}' not found in d_models")
        return res.data[0]["function_code"]

    def latest_snapshot(self, before=None):
        """(date string, rows) of the latest paper snapshot, or (None, []).

        before: only look at snapshots strictly before this ISO date.
        """
        q = (self.supabase.table("f_portfolio_value")
             .select("portfolio_date")
             .eq("model_hash", self.model_hash)
             .eq("backtesting", False))
        if before:
            q = q.lt("portfolio_date", before)
        res = q.order("portfolio_date", desc=True).limit(1).execute()
        if not res.data:
            return None, []
        latest_date = res.data[0]["portfolio_date"]
        rows = (self.supabase.table("f_portfolio_value")
                .select("*")
                .eq("model_hash", self.model_hash)
                .eq("backtesting", False)
                .eq("portfolio_date", latest_date)
                .execute()).data
        return latest_date, rows

    def delete_paper_rows(self, day):
        """Remove this model's paper rows for one day (used by --force)."""
        for table, col in (("f_portfolio_value", "portfolio_date"), ("f_portfolio_transaction", "transaction_date")):
            (self.supabase.table(table).delete()
             .eq("model_hash", self.model_hash)
             .eq("backtesting", False)
             .gte(col, day)
             .execute())

    # ---------- the daily run ----------
    def run(self, run_date=None, dry_run=False, force=False):
        """Run the strategy once. Returns a dict summary of what happened."""
        run_date = run_date or datetime.now(timezone.utc)
        # One snapshot per calendar day (UTC), stored at midnight.
        snapshot_date = datetime(run_date.year, run_date.month, run_date.day)

        day = snapshot_date.date().isoformat()
        last_date, last_rows = self.latest_snapshot()
        ran_today = bool(last_date) and str(last_date)[:10] >= day
        if ran_today and not force:
            self.log(f"Already ran for {day} (latest snapshot {last_date}). Use --force to run again.")
            return {"skipped": True, "date": day}
        if ran_today:
            # Redo today from the snapshot before today, and replace today's rows.
            last_date, last_rows = self.latest_snapshot(before=day)

        # Starting portfolio
        if last_rows:
            cash = sum(float(r["amount"]) for r in last_rows if r["ticker"] == "cash")
            holdings = [{"ticker": r["ticker"], "amount": float(r["amount"])}
                        for r in last_rows if r["ticker"] != "cash" and float(r["amount"]) != 0]
            last_prices = {r["ticker"]: float(r["snapshot_price"]) for r in last_rows}
            self.log(f"Loaded paper portfolio from {last_date}: cash {cash:,.2f}, {len(holdings)} positions")
        else:
            cash = self.starting_cash
            holdings = []
            last_prices = {}
            self.log(f"No paper portfolio yet. Starting with {cash:,.2f} in cash.")

        portfolio = Portfolio(cash, current_holding=holdings)

        # Market data and strategy, wired like model_runner / Backtest
        strategy_function = load_strategy_function(self.model_name, self.load_model_code())
        providers = self.providers or build_providers(
            lookback_days=self.lookback_days,
            binance_tickers=self.binance_tickers,
            yfinance_tickers=self.yfinance_tickers,
            end_date=run_date.replace(tzinfo=None),
        )
        market = Market(providers)
        strategy = Strategy(
            providers=providers,
            strategy_function=strategy_function,
            get_market_data=market.get_data_until,
            get_portfolio_data=portfolio.get_holding,
        )
        now = run_date.replace(tzinfo=None)
        market_data = market.get_data_until(now)

        orders = strategy.get_orders(now) or []

        # Portfolio.place_orders uses a huge placeholder price when a ticker is
        # missing, which would turn a sell into free money. Drop those orders.
        priced_orders = []
        for o in orders:
            price = latest_price(market_data, o.ticker)
            if price is None or not (o.amount and o.amount > 0) or math.isnan(o.amount):
                self.log(f"Skipping order {o.type_of_order} {o.amount} {o.ticker}: no price or bad amount")
                continue
            o.price = price
            priced_orders.append(o)

        portfolio.place_orders(priced_orders, market_data)
        filled = [o for o in priced_orders if o.accepted == "Y"]
        rejected = [o for o in priced_orders if o.accepted != "Y"]

        # Value the new portfolio
        snapshot = []
        total_value = 0.0
        for h in portfolio.get_holding():
            if h["ticker"] == "cash":
                price = 1.0
            else:
                price = latest_price(market_data, h["ticker"])
                if price is None:
                    # GUESS: keep the last known price when today's is missing.
                    price = last_prices.get(h["ticker"], 0.0)
                    self.log(f"Warning: no price for {h['ticker']}, using last known {price}")
            snapshot.append({"ticker": h["ticker"], "amount": float(h["amount"]), "price": price})
            total_value += float(h["amount"]) * price

        for o in filled:
            self.log(f"FILLED   {o.type_of_order.upper():4} {o.amount} {o.ticker} @ {o.price:,.4f}")
        for o in rejected:
            self.log(f"REJECTED {o.type_of_order.upper():4} {o.amount} {o.ticker} @ {o.price:,.4f} (cash or holdings too low)")
        self.log(f"Portfolio value on {snapshot_date.date()}: {total_value:,.2f}")

        if dry_run:
            self.log("Dry run: nothing written to Supabase.")
        else:
            if ran_today:
                self.delete_paper_rows(day)
            for o in filled:
                upsert_portfolio_transaction(self.supabase, self.model_name, snapshot_date,
                                             o.type_of_order, o.ticker, float(o.amount), float(o.price), PAPER_TAG)
            for s in snapshot:
                upsert_portfolio_value(self.supabase, self.model_name, snapshot_date,
                                       s["ticker"], s["amount"], s["price"], PAPER_TAG)
            self.log(f"Saved {len(filled)} transactions and {len(snapshot)} holdings to Supabase.")

        return {
            "skipped": False,
            "date": snapshot_date.date().isoformat(),
            "filled": filled,
            "rejected": rejected,
            "snapshot": snapshot,
            "total_value": total_value,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Paper trade a stored strategy (no real orders).")
    parser.add_argument("--model", help="model_name in d_models (env PAPER_MODEL also works)")
    parser.add_argument("--list", action="store_true", help="list models and exit")
    parser.add_argument("--starting-cash", type=float, default=DEFAULT_STARTING_CASH)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    parser.add_argument("--binance-tickers", default=",".join(DEFAULT_BINANCE_TICKERS),
                        help="comma separated, empty to skip Binance")
    parser.add_argument("--yfinance-tickers", default=",".join(DEFAULT_YFINANCE_TICKERS),
                        help="comma separated, empty to skip Yahoo Finance")
    parser.add_argument("--dry-run", action="store_true", help="print orders, do not write to Supabase")
    parser.add_argument("--force", action="store_true", help="run even if today already has a snapshot")
    args = parser.parse_args(argv)

    client = get_supabase_client()

    if args.list:
        for m in client.table("d_models").select("model_name").execute().data:
            print(m["model_name"])
        return 0

    model = args.model or os.environ.get("PAPER_MODEL")
    if not model:
        parser.error("--model is required (or set PAPER_MODEL)")

    split = lambda s: [t.strip() for t in s.split(",") if t.strip()]
    trader = PaperTrader(
        client, model,
        starting_cash=args.starting_cash,
        lookback_days=args.lookback_days,
        binance_tickers=split(args.binance_tickers),
        yfinance_tickers=split(args.yfinance_tickers),
    )
    trader.run(dry_run=args.dry_run, force=args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
