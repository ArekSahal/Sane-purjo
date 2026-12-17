import pytest


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("MAD_PURJO_DEMO_DATA", "1")
    from app import app
    return app.test_client()


def test_templates_endpoint_lists_all_three(client):
    data = client.get("/api/strategy-templates").get_json()
    assert {t["key"] for t in data["templates"]} == {"ma_crossover", "periodic_rebalance", "market_cap_weighting"}
    assert data["demo_data"] is True


def test_backtest_endpoint_returns_strategy_and_benchmark(client):
    res = client.post("/api/backtests", json={
        "template": "periodic_rebalance", "assets": ["spy", "TLT"],
        "params": {"frequency": "quarterly", "weights": {"SPY": 60, "TLT": 40}},
        "start_date": "2021-01-01", "end_date": "2022-12-31", "initial_capital": 5000,
    })
    assert res.status_code == 200, res.get_json()
    data = res.get_json()
    assert data["assets"] == ["SPY", "TLT"]
    for side in ("strategy", "benchmark"):
        m = data[side]["metrics"]
        assert set(m) >= {"total_return", "max_drawdown", "sharpe"}
        assert data[side]["equity_curve"][0]["value"] == pytest.approx(5000, rel=1e-3)


@pytest.mark.parametrize("body, msg", [
    ({"template": "x"}, "template"),
    ({"template": "ma_crossover", "assets": ["SPY"], "params": {"short_window": "abc"},
      "start_date": "2021-01-01", "end_date": "2022-01-01"}, "whole number"),
    ({"template": "ma_crossover", "assets": ["SPY"], "start_date": "2022-01-01", "end_date": "2021-01-01"}, "after"),
    ({"template": "periodic_rebalance", "assets": [], "start_date": "2021-01-01", "end_date": "2022-01-01"}, "asset"),
])
def test_backtest_endpoint_rejects_bad_input(client, body, msg):
    res = client.post("/api/backtests", json=body)
    assert res.status_code == 400
    assert msg in res.get_json()["error"]
