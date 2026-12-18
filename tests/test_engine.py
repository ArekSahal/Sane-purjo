import numpy as np
import pandas as pd
import pytest

from engine.indicators import compute, rsi
from engine.jobs import run_jobs
from engine.runner import paper_step, run_strategy
from engine.simulate import rebalance_flags, rebalance_to, simulate
from engine.spec import SpecError, normalize_ticker, validate_spec


def closes_frame(paths, start="2020-01-01", periods=900, freq="B"):
    idx = pd.date_range(start, periods=periods, freq=freq)
    return pd.DataFrame({t: f(np.arange(periods)) for t, f in paths.items()}, index=idx)


def ind(kind, window=None, value=None, scale=None):
    return {"kind": kind, "window": window, "value": value, "scale": scale}


# --------------------------------------------------------------------------- spec

def test_normalize_ticker_per_market():
    assert normalize_ticker("us", "brk.b") == "BRK-B"
    assert normalize_ticker("se", "volv b") == "VOLV-B.ST"
    assert normalize_ticker("se", "ERIC-B.ST") == "ERIC-B.ST"
    assert normalize_ticker("crypto", "BTCUSDT") == "BTC"
    assert normalize_ticker("crypto", "eth-usd") == "ETH"


def test_validate_spec_defaults_and_errors():
    spec = validate_spec({"market": "us", "universe": ["aapl", "AAPL", "msft"]})
    assert spec["universe"] == ["AAPL", "MSFT"]
    assert spec["rebalance"] == "monthly" and spec["cost_pct"] == 0.1 and spec["entry"] is None
    with pytest.raises(SpecError) as err:
        validate_spec({"market": "us", "universe": [], "rebalance": "hourly",
                       "entry": {"combine": "all", "rules": [{"left": ind("sma"), "op": "gt", "right": ind("price")}]}})
    text = str(err.value)
    assert "at least one asset" in text and "rebalance" in text and "window" in text
    with pytest.raises(SpecError):
        validate_spec({"market": "forex", "universe": ["EURUSD"]})


def test_fixed_weights_in_percent_are_scaled():
    spec = validate_spec({"market": "crypto", "universe": ["BTC"], "weighting": "fixed",
                          "fixed_weights": [{"ticker": "BTC", "weight": 60}, {"ticker": "ETH", "weight": 40}]})
    assert spec["universe"] == ["BTC", "ETH"]
    assert [round(f["weight"], 2) for f in spec["fixed_weights"]] == [0.6, 0.4]


# --------------------------------------------------------------------------- indicators

def test_indicators_basic_values():
    df = pd.DataFrame({"A": [1.0, 2, 3, 4, 5]})
    assert compute(ind("sma", 2), df, 252)["A"].tolist()[1:] == [1.5, 2.5, 3.5, 4.5]
    assert compute(ind("return", 2), df, 252)["A"].iloc[-1] == pytest.approx(5 / 3 - 1)
    assert compute(ind("drawdown", 3), pd.DataFrame({"A": [10.0, 8, 9]}), 252)["A"].iloc[-1] == pytest.approx(-0.1)
    assert rsi(df, 2)["A"].iloc[-1] == 100.0  # only gains


# --------------------------------------------------------------------------- trading

def test_rebalance_to_respects_cash_fees_and_whole_units():
    pos, cash, trades = rebalance_to({}, 1000.0, {"A": 30.0, "B": 70.0}, {"A": 0.5, "B": 0.5},
                                     fee_pct=0.1, fee_min=1.0, whole_units=True)
    assert cash >= 0
    assert pos == {"A": 16, "B": 7}
    assert all(t["fee"] >= 1.0 for t in trades)
    # Selling everything when the target drops the asset.
    pos2, cash2, trades2 = rebalance_to(pos, cash, {"A": 30.0, "B": 70.0}, {"A": 1.0})
    assert "B" not in pos2 and any(t["side"] == "sell" and t["ticker"] == "B" for t in trades2)
    assert cash2 >= 0


def test_rebalance_flags_first_day_of_month():
    idx = pd.bdate_range("2024-01-01", "2024-03-31")
    flags = rebalance_flags(idx, "monthly")
    assert list(idx[flags.values].strftime("%m-%d")) == ["01-01", "02-01", "03-01"]


def test_trend_strategy_moves_to_cash_and_trades_next_day():
    # A rises then crashes; with a price > SMA(20) rule the strategy should exit.
    up_then_down = lambda n: np.where(n < 400, 100 + n, 500 - (n - 400) * 0.8)
    data = closes_frame({"A": up_then_down}, periods=700)
    spec = validate_spec({"market": "us", "universe": ["A"], "rebalance": "daily", "cost_pct": 0,
                          "entry": {"combine": "all", "rules": [{"left": ind("price"), "op": "gt", "right": ind("sma", 20)}]}})
    sim = simulate(spec, data, start=data.index[30])
    last_target = sim.decisions[-1][1]
    assert last_target == {}
    # Buy-and-hold would lose most of the gain; the trend rule keeps more of it.
    assert sim.equity.iloc[-1] > 10000 * (data["A"].iloc[-1] / data["A"].iloc[30])
    # Trades never fill on the decision day itself.
    first_decision_day = sim.decisions[0][0].strftime("%Y-%m-%d")
    assert all(t["date"] != first_decision_day for t in sim.trades[:1])


def test_ranking_picks_strongest_momentum():
    data = closes_frame({
        "FAST": lambda n: 100 * 1.003 ** n,
        "SLOW": lambda n: 100 * 1.0005 ** n,
        "DOWN": lambda n: 100 * 0.999 ** n,
    })
    spec = validate_spec({"market": "us", "universe": ["FAST", "SLOW", "DOWN"], "rebalance": "monthly",
                          "ranking": {"by": ind("return", 60), "order": "desc", "top_n": 1}})
    sim = simulate(spec, data, start=data.index[100])
    assert sim.decisions[-1][1] == {"FAST": 1.0}


def test_regime_filter_and_exit_hysteresis():
    data = closes_frame({"A": lambda n: 100 + 10 * np.sin(n / 10)}, periods=400)
    bench = pd.Series(np.linspace(200, 100, 400), index=data.index)  # falling market
    spec = validate_spec({
        "market": "us", "universe": ["A"], "rebalance": "daily",
        "entry": {"combine": "all", "rules": [{"left": ind("rsi", 14), "op": "lt", "right": ind("const", value=30)}]},
        "exit": {"combine": "all", "rules": [{"left": ind("rsi", 14), "op": "gt", "right": ind("const", value=70)}]},
        "regime": {"combine": "all", "rules": [{"left": ind("price"), "op": "gt", "right": ind("sma", 50)}]},
    })
    sim = simulate(spec, data, benchmark=bench, start=data.index[60])
    assert all(t == {} for _, t in sim.decisions)  # market never above its SMA, so always cash
    sim2 = simulate(spec, data, benchmark=None, start=data.index[60])
    assert sim2.warnings and any(t for _, t in sim2.decisions)


def test_inverse_volatility_gives_calm_asset_more_weight():
    rng = np.random.default_rng(1)
    data = closes_frame({
        "CALM": lambda n: 100 * np.exp(np.cumsum(0.002 * rng.standard_normal(len(n)))),
        "WILD": lambda n: 100 * np.exp(np.cumsum(0.03 * rng.standard_normal(len(n)))),
    }, periods=300)
    spec = validate_spec({"market": "us", "universe": ["CALM", "WILD"], "weighting": "inverse_volatility",
                          "max_position_weight": 0.8})
    sim = simulate(spec, data, start=data.index[100])
    w = sim.decisions[-1][1]
    assert w["CALM"] > w["WILD"] and w["CALM"] <= 0.8


# --------------------------------------------------------------------------- runner + paper

def _run(spec_raw, data, bench=None, today=None):
    spec = validate_spec(spec_raw)
    today = today or data.index[-1] + pd.Timedelta(days=1)
    return spec, run_strategy(spec, data, bench, today=today)


def test_run_strategy_outputs_and_missing_tickers():
    data = closes_frame({"A": lambda n: 100 + n * 0.1, "SPY": lambda n: 300 + n * 0.05}, periods=800)
    spec, run = _run({"market": "us", "universe": ["A", "NOPE"], "backtest_years": 2}, data, data["SPY"])
    assert run["metrics"]["total_return"] > 0
    assert run["benchmark_metrics"]["total_return"] > 0
    assert any("NOPE" in w for w in run["warnings"])
    rec = run["recommendation"]
    assert rec["targets"][0]["ticker"] == "A" and rec["as_of"] == data.index[-1].strftime("%Y-%m-%d")
    assert len(run["equity_curve"]) <= 260


def test_paper_step_follows_strategy_once_with_fx_and_fees():
    data = closes_frame({"A": lambda n: 100 + n * 0.1, "B": lambda n: 50 + n * 0.05}, periods=500)
    spec, run = _run({"market": "us", "universe": ["A", "B"], "rebalance": "monthly"}, data)
    portfolio = {"id": "p1", "market": "us", "cash": 100000, "holdings": [], "last_signal_date": None,
                 "fees_enabled": True, "fee_pct": 0.25, "fee_min": 1, "whole_shares": True, "currency": "SEK"}
    updates, trades, snap = paper_step(portfolio, run, fx=10.0)
    assert {t["ticker"] for t in trades} == {"A", "B"}
    assert all(t["fee"] >= 1 for t in trades)
    assert updates["cash"] >= 0 and abs(updates["value"] - 100000) < 1000
    assert all(float(h["quantity"]).is_integer() for h in updates["holdings"])
    # Same run again: the decision was already executed, so no new trades.
    again = paper_step({**portfolio, **updates}, run, fx=10.0)
    assert again[1] == []


class FakeDB:
    def __init__(self, strategies, portfolios):
        self.s = {s["id"]: dict(s) for s in strategies}
        self.p = {p["id"]: dict(p) for p in portfolios}
        self.recs, self.trades, self.snaps = [], [], []

    def strategies(self, mode):
        return [s for s in self.s.values() if mode == "daily" or s["status"] == "pending"]

    def strategies_by_id(self, ids):
        return [self.s[i] for i in ids]

    def portfolios(self, mode):
        ok = ("pending",) if mode == "process" else ("pending", "active")
        return [p for p in self.p.values() if p["status"] in ok]

    def update_strategy(self, sid, fields):
        self.s[sid].update(fields)

    def upsert_recommendation(self, row):
        self.recs.append(row)

    def update_portfolio(self, pid, fields):
        self.p[pid].update(fields)

    def insert_trades(self, rows):
        self.trades += rows

    def upsert_snapshot(self, row):
        self.snaps.append(row)


def test_run_jobs_end_to_end_with_fake_data():
    data = {
        "us": closes_frame({"AAPL": lambda n: 100 + n * 0.2, "SPY": lambda n: 400 + n * 0.1}, periods=1400),
        "crypto": closes_frame({"BTC": lambda n: 1000 + n * 5, "ETH": lambda n: 100 + n}, start="2021-08-01", periods=1400, freq="D"),
    }

    def fetch(market, tickers, start, today=None):
        if market == "se":
            raise RuntimeError("offline")
        return data[market]

    db = FakeDB(
        strategies=[
            {"id": "s1", "user_id": "u", "status": "pending", "spec": {"market": "us", "universe": ["AAPL"]}},
            {"id": "s2", "user_id": "u", "status": "ready", "spec": {"market": "crypto", "universe": ["BTC", "ETH"]}},
            {"id": "s3", "user_id": "u", "status": "pending", "spec": {"market": "se", "universe": ["VOLV-B"]}},
            {"id": "s4", "user_id": "u", "status": "pending", "spec": {"market": "us", "universe": []}},
        ],
        portfolios=[{"id": "p1", "user_id": "u", "strategy_id": "s2", "status": "pending", "currency": "SEK",
                     "cash": 10000, "holdings": [], "fees_enabled": False}],
    )
    summary = run_jobs(db, "process", fetch=fetch, fx=lambda a, b: 10.0, today=pd.Timestamp("2025-05-01"))
    assert db.s["s1"]["status"] == "ready" and db.s["s1"]["backtest"]["metrics"]["total_return"] > 0
    assert db.s["s2"]["status"] == "ready"  # pulled in by its pending portfolio
    assert db.s["s3"]["status"] == "error" and "Swedish" in db.s["s3"]["error"]
    assert db.s["s4"]["status"] == "error"
    assert db.p["p1"]["status"] == "active" and db.trades and db.snaps
    assert summary["strategies_ok"] == 2 and summary["portfolios_updated"] == 1


# --------------------------------------------------------------------------- market cap

def test_market_cap_ranking_follows_price_and_share_changes():
    data = closes_frame({
        "BIG": lambda n: np.full(len(n), 100.0),
        "GROW": lambda n: 20 + n * 0.2,          # overtakes BIG by price x shares around bar 400
        "ISSUE": lambda n: np.full(len(n), 30.0),  # becomes the largest after a share issue
    })
    shares = pd.DataFrame({"BIG": [10.0], "GROW": [10.0], "ISSUE": [10.0]}, index=[data.index[0]])
    shares.loc[data.index[700], "ISSUE"] = 100.0
    shares = shares.sort_index()
    spec = validate_spec({"market": "us", "universe": ["BIG", "GROW", "ISSUE"], "rebalance": "monthly",
                          "ranking": {"by": {"kind": "market_cap"}, "order": "desc", "top_n": 1}})
    assert spec["ranking"]["by"]["kind"] == "market_cap" and spec["ranking"]["by"]["window"] is None
    sim = simulate(spec, data, start=data.index[0], shares=shares)
    held = [(d, list(w)) for d, w in sim.decisions]
    assert held[0][1] == ["BIG"]
    assert any(w == ["GROW"] for d, w in held if d < data.index[700])
    assert held[-1][1] == ["ISSUE"]


def test_market_cap_without_share_counts_reports_problems():
    data = closes_frame({"A": lambda n: 100 + n * 0.1, "B": lambda n: 50 + n * 0.1}, periods=800)
    spec = validate_spec({"market": "us", "universe": ["A", "B"], "backtest_years": 2,
                          "ranking": {"by": {"kind": "market_cap"}, "top_n": 1}})
    from engine.runner import StrategyDataError
    with pytest.raises(StrategyDataError):
        run_strategy(spec, data, None, today=data.index[-1] + pd.Timedelta(days=1))
    shares = pd.DataFrame({"A": [5.0]}, index=[data.index[0]])
    shares.attrs["current_only"] = ["A"]
    run = run_strategy(spec, data, None, today=data.index[-1] + pd.Timedelta(days=1), shares=shares)
    assert any("No share count for B" in w for w in run["warnings"])
    assert any("No share-count history for A" in w for w in run["warnings"])
    assert run["recommendation"]["targets"][0]["ticker"] == "A"


def test_run_jobs_fetches_share_counts_only_for_market_cap_strategies():
    data = {"us": closes_frame({"A": lambda n: 100 + n * 0.1, "B": lambda n: 90 + n * 0.2,
                                "SPY": lambda n: 400 + n * 0.1}, periods=1400)}
    asked = []

    def shares(market, tickers, start):
        asked.append((market, tickers))
        return pd.DataFrame({"A": [10.0], "B": [10.0]}, index=[pd.Timestamp("2015-01-01")])

    db = FakeDB(strategies=[
        {"id": "cap", "user_id": "u", "status": "pending",
         "spec": {"market": "us", "universe": ["A", "B"], "ranking": {"by": {"kind": "market_cap"}, "top_n": 1}}},
        {"id": "plain", "user_id": "u", "status": "pending", "spec": {"market": "us", "universe": ["A"]}},
    ], portfolios=[])
    summary = run_jobs(db, "process", fetch=lambda m, t, s, today=None: data[m], fx=lambda a, b: 1.0,
                       today=pd.Timestamp("2025-05-01"), fetch_share_counts=shares)
    assert summary["strategies_ok"] == 2
    assert asked == [("us", ["A", "B"])]
    assert db.s["cap"]["recommendation"]["targets"][0]["ticker"] == "B"


def test_fetch_shares_uses_history_or_falls_back_to_current_count(monkeypatch):
    import sys
    import types

    from engine.data import fetch_shares

    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol
            self.fast_info = {"shares": 500.0} if symbol == "FLAT.ST" else {}
            self.info = {"circulatingSupply": 19e6} if symbol == "BTC-USD" else {}

        def get_shares_full(self, start=None):
            if self.symbol == "HIST.ST":
                idx = pd.DatetimeIndex(["2022-03-05 00:00", "2022-03-05 12:00", "2023-06-01"]).tz_localize("UTC")
                return pd.Series([100.0, 110.0, 120.0], index=idx)
            return None

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=FakeTicker))
    df = fetch_shares("se", ["HIST.ST", "FLAT.ST", "NONE.ST", "^OMX"], "2021-01-01")
    assert list(df.columns) == ["HIST.ST", "FLAT.ST"]
    assert df.attrs["current_only"] == ["FLAT.ST"]
    hist = df["HIST.ST"].dropna()
    assert hist.loc["2021-01-01"] == 110.0 and hist.loc["2022-03-05"] == 110.0 and hist.iloc[-1] == 120.0
    assert df["FLAT.ST"].dropna().iloc[0] == 500.0
    crypto = fetch_shares("crypto", ["BTC"], "2021-01-01")
    assert crypto["BTC"].iloc[0] == 19e6 and crypto.attrs["current_only"] == ["BTC"]
