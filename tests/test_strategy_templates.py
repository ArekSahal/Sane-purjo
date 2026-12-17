import numpy as np
import pandas as pd
import pytest

from demo_data import FakeProvider
from strategy_templates import compute_metrics, run_strategy_backtest


def fake_factory(paths=None):
    return lambda tickers, s, e: FakeProvider(tickers, s, e, paths=paths)


def run(template, assets, params, start="2022-01-01", end="2022-12-31", paths=None):
    return run_strategy_backtest(template, assets, params, start, end,
                                 initial_capital=10000, provider_factory=fake_factory(paths))


def test_compute_metrics_known_curve():
    idx = pd.date_range("2022-01-01", periods=5)
    m = compute_metrics(pd.Series([100, 120, 90, 110, 130], index=idx))
    assert m["total_return"] == pytest.approx(0.30)
    assert m["max_drawdown"] == pytest.approx(90 / 120 - 1)
    assert m["sharpe"] is not None


def test_benchmark_matches_equal_weight_buy_and_hold():
    flat = lambda n: np.full(n, 50.0)
    double = lambda n: np.linspace(100, 200, n)
    res = run("periodic_rebalance", ["AAA", "BBB"], {"frequency": "monthly"},
              paths={"AAA": flat, "BBB": double})
    bench = res["benchmark"]
    # Half in a flat asset, half in one that goes up: value ends well above start.
    assert bench["metrics"]["total_return"] > 0.3
    assert len(bench["trades"]) == 2
    assert all(t["side"] == "buy" for t in bench["trades"])


def test_periodic_rebalance_trades_monthly_and_stays_invested():
    res = run("periodic_rebalance", ["AAA", "BBB", "CCC"],
              {"frequency": "monthly", "weights": {"AAA": 50, "BBB": 30, "CCC": 20}})
    strat = res["strategy"]
    trade_months = {t["date"][:7] for t in strat["trades"]}
    assert len(trade_months) >= 11  # first day plus (almost) every month
    assert strat["equity_curve"][0]["value"] == pytest.approx(10000, rel=1e-3)
    m = strat["metrics"]
    assert m["total_return"] is not None and m["max_drawdown"] <= 0


def test_ma_crossover_goes_to_cash_in_downtrend():
    # Up for a while, then a steep fall: the strategy should exit and beat buy-and-hold.
    def up_then_down(n):
        half = n // 2
        return np.concatenate([np.linspace(100, 200, half), np.linspace(200, 60, n - half)])

    res = run("ma_crossover", ["AAA"], {"short_window": 10, "long_window": 40},
              start="2022-01-01", end="2023-12-31", paths={"AAA": up_then_down})
    sides = [t["side"] for t in res["strategy"]["trades"]]
    assert "buy" in sides and "sell" in sides
    assert res["strategy"]["metrics"]["total_return"] > res["benchmark"]["metrics"]["total_return"]
    assert res["strategy"]["metrics"]["max_drawdown"] > res["benchmark"]["metrics"]["max_drawdown"]


def test_market_cap_weighting_keeps_top_n():
    res = run("market_cap_weighting", ["AAA", "BBB", "CCC"], {"top_n": 2, "frequency": "quarterly"})
    bought = {t["ticker"] for t in res["strategy"]["trades"] if t["side"] == "buy"}
    # FakeProvider gives later tickers more volume, so CCC and BBB are "largest".
    assert bought == {"BBB", "CCC"}


def test_bad_inputs_raise_clear_errors():
    with pytest.raises(ValueError, match="short window"):
        run("ma_crossover", ["AAA"], {"short_window": 50, "long_window": 20})
    with pytest.raises(ValueError, match="at least one asset"):
        run("periodic_rebalance", [" "], {})
    with pytest.raises(ValueError, match="Unknown template"):
        run("nope", ["AAA"], {})
