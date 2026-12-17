"""Offline tests for src/papper_trading.py: fake Supabase, synthetic prices, no network.

Run: python -m pytest tests/  (or python tests/test_paper_trading.py)
"""
import os
import sys
import types
from datetime import datetime

import numpy as np
import pandas as pd

# Stub network-heavy modules before importing project code.
for name in ["yfinance", "supabase", "dotenv", "binance", "binance.client", "tqdm",
             "matplotlib", "matplotlib.pyplot", "matplotlib.ticker"]:
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["supabase"].create_client = lambda *a, **k: None
sys.modules["binance"].Client = sys.modules["binance.client"].Client = lambda *a, **k: None
sys.modules["binance"].ThreadedWebsocketManager = sys.modules["binance"].ThreadedDepthCacheManager = None
sys.modules["tqdm"].tqdm = lambda x, **k: x
sys.modules["dotenv"].load_dotenv = lambda *a, **k: None
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import papper_trading as pt  # noqa: E402
from backtesting import ExchangeDataProvider  # noqa: E402


class FakeQuery:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload = db, table, [], "select", None
        self._order, self._limit = None, None

    def select(self, *_):
        return self

    def delete(self):
        self.op = "delete"
        return self

    def upsert(self, data, on_conflict=None):
        self.op, self.payload, self.key = "upsert", data, on_conflict[0]
        return self

    def eq(self, c, v):
        self.filters.append(lambda r: r.get(c) == v); return self

    def lt(self, c, v):
        self.filters.append(lambda r: str(r.get(c)) < v); return self

    def gte(self, c, v):
        self.filters.append(lambda r: str(r.get(c)) >= v); return self

    def order(self, c, desc=False):
        self._order = (c, desc); return self

    def limit(self, n):
        self._limit = n; return self

    def execute(self):
        rows = self.db.setdefault(self.table, [])
        if self.op == "upsert":
            rows[:] = [r for r in rows if r.get(self.key) != self.payload[self.key]] + [self.payload]
            return types.SimpleNamespace(data=[self.payload])
        match = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "delete":
            rows[:] = [r for r in rows if r not in match]
            return types.SimpleNamespace(data=match)
        if self._order:
            match = sorted(match, key=lambda r: str(r[self._order[0]]), reverse=self._order[1])
        if self._limit:
            match = match[: self._limit]
        return types.SimpleNamespace(data=match)


class FakeSupabase:
    def __init__(self):
        self.db = {}

    def table(self, name):
        return FakeQuery(self.db, name)


class FakeProvider(ExchangeDataProvider):
    def __init__(self, prices, end):
        super().__init__(list(prices))
        idx = pd.date_range(end=end, periods=30, freq="D")
        cols = {}
        for t, p in prices.items():
            for f in ["Open", "High", "Low", "Close", "Volume"]:
                cols[(t, f)] = np.full(len(idx), float(p))
        self.df = pd.DataFrame(cols, index=idx)

    def download_data(self):
        return self.df.copy()

    def calculate_market_cap(self, data):
        return data


STRATEGY = '''
def buy_btc_sell_eth(current_date, get_market_data, get_portfolio_data):
    holdings = {h["ticker"]: h["amount"] for h in get_portfolio_data()}
    orders = []
    if holdings.get("ETHUSDT", 0) > 0:
        orders.append(Order("binance", "ETHUSDT", "sell", holdings["ETHUSDT"], current_date))
    if holdings.get("cash", 0) >= 100:
        orders.append(Order("binance", "BTCUSDT", "buy", 1, current_date))
    orders.append(Order("binance", "NOPEUSDT", "sell", 5, current_date))  # no price: must be skipped
    return orders
'''


def make(db=None, price=100.0, day=datetime(2026, 11, 25, 21, 0)):
    db = db or FakeSupabase()
    db.table("d_models").upsert({"model_name": "buy_btc_sell_eth", "function_code": STRATEGY},
                                on_conflict=["model_name"]).execute()
    prov = {"binance": FakeProvider({"BTCUSDT": price, "ETHUSDT": 10.0}, day)}
    return db, pt.PaperTrader(db, "buy_btc_sell_eth", starting_cash=1000, providers=prov, verbose=False), day


def paper_rows(db, table):
    return [r for r in db.db.get(table, []) if r["backtesting"] is False]


def test_first_run_starts_from_cash_and_writes_snapshot():
    db, trader, day = make()
    res = trader.run(run_date=day)
    assert [o.ticker for o in res["filled"]] == ["BTCUSDT"]
    snap = {r["ticker"]: r["amount"] for r in paper_rows(db, "f_portfolio_value")}
    assert snap == {"BTCUSDT": 1.0, "cash": 900.0}
    assert len(paper_rows(db, "f_portfolio_transaction")) == 1
    assert res["total_value"] == 1000.0


def test_same_day_is_skipped_and_next_day_continues():
    db, trader, day = make()
    trader.run(run_date=day)
    assert trader.run(run_date=day)["skipped"]
    res = trader.run(run_date=datetime(2026, 11, 26, 21, 0))
    assert not res["skipped"]
    latest = {r["ticker"]: r["amount"] for r in paper_rows(db, "f_portfolio_value")
              if r["portfolio_date"].startswith("2026-11-26")}
    assert latest == {"BTCUSDT": 2.0, "cash": 800.0}


def test_force_redoes_today_from_previous_snapshot():
    db, trader, day = make()
    trader.run(run_date=day)
    trader.run(run_date=day, force=True)
    snap = {r["ticker"]: r["amount"] for r in paper_rows(db, "f_portfolio_value")}
    assert snap == {"BTCUSDT": 1.0, "cash": 900.0}  # not 2 BTC
    assert len(paper_rows(db, "f_portfolio_transaction")) == 1


def test_dry_run_writes_nothing():
    db, trader, day = make()
    trader.run(run_date=day, dry_run=True)
    assert not db.db.get("f_portfolio_value") and not db.db.get("f_portfolio_transaction")


def test_backtest_rows_are_ignored():
    db, trader, day = make()
    db.table("f_portfolio_value").upsert({"trx_hash": 1, "model_hash": trader.model_hash, "backtesting": True,
                                          "portfolio_date": "2027-01-01T00:00:00", "ticker": "cash",
                                          "amount": 5.0, "snapshot_price": 1.0}, on_conflict=["trx_hash"]).execute()
    res = trader.run(run_date=day)
    assert not res["skipped"]
    assert {s["ticker"]: s["amount"] for s in res["snapshot"]} == {"BTCUSDT": 1.0, "cash": 900.0}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
