"""Data providers are tested against canned API responses (no network, no keys)."""
from datetime import datetime, timezone

import pandas as pd
import pytest

import data_providers as dp


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_CACHE_DIR", "0")


def fake_http(routes, calls=None):
    def _get(url, params=None, headers=None, **kwargs):
        if calls is not None:
            calls.append((url, params, headers))
        for fragment, payload in routes.items():
            if fragment in url:
                return payload(params) if callable(payload) else payload
        raise RuntimeError(f"unexpected url {url}")
    return _get


def test_fmp_returns_adjusted_prices_and_real_market_cap(monkeypatch):
    prices = [
        {"symbol": "AAPL", "date": "2024-01-03", "adjOpen": 2, "adjHigh": 3, "adjLow": 1, "adjClose": 2.5, "volume": 100},
        {"symbol": "AAPL", "date": "2024-01-02", "adjOpen": 1, "adjHigh": 2, "adjLow": 1, "adjClose": 1.5, "volume": 200},
    ]
    caps = [{"symbol": "AAPL", "date": "2024-01-02", "marketCap": 3e12}]
    calls = []
    monkeypatch.setattr(dp, "http_get_json", fake_http({
        "dividend-adjusted": prices, "historical-market-capitalization": caps,
    }, calls))

    p = dp.FMPProvider(["AAPL"], "2024-01-01", "2024-01-04", api_key="secret")
    data = p.calculate_market_cap(p.download_data())

    assert list(data.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    assert data[("AAPL", "Close")].tolist() == [1.5, 2.5]
    # Real cap, forward-filled over the day FMP skipped
    assert data[("AAPL", "MarketCap")].tolist() == [3e12, 3e12]
    assert not p.market_cap_is_estimate
    # End date is converted from exclusive to inclusive, key passed as apikey
    assert calls[0][1] == {"symbol": "AAPL", "from": "2024-01-01", "to": "2024-01-03", "apikey": "secret"}


def test_fmp_skips_tickers_that_fail(monkeypatch):
    def routes(url, params=None, **kw):
        if params["symbol"] == "BAD":
            raise RuntimeError("HTTP 402")
        return [{"date": "2024-01-02", "adjOpen": 1, "adjHigh": 1, "adjLow": 1, "adjClose": 1, "volume": 1}]
    monkeypatch.setattr(dp, "http_get_json", routes)
    data = dp.FMPProvider(["GOOD", "BAD"], "2024-01-01", "2024-01-03", api_key="k").download_data()
    assert set(data.columns.get_level_values(0)) == {"GOOD"}


def test_tiingo_maps_adjusted_fields_and_sends_token_header(monkeypatch):
    rows = [{"date": "2024-01-02T00:00:00.000Z", "adjOpen": 1, "adjHigh": 2, "adjLow": 0.5, "adjClose": 1.5, "adjVolume": 10}]
    calls = []
    monkeypatch.setattr(dp, "http_get_json", fake_http({"/prices": rows}, calls))
    p = dp.TiingoProvider(["MSFT"], "2024-01-01", "2024-01-03", api_key="tok")
    data = p.calculate_market_cap(p.download_data())
    assert data.index[0] == pd.Timestamp("2024-01-02")
    assert data[("MSFT", "MarketCap")].iloc[0] == 15
    assert calls[0][2]["Authorization"] == "Token tok"
    assert p.market_cap_is_estimate


def test_base_asset():
    assert dp.base_asset("BTCUSDT") == "BTC"
    assert dp.base_asset("ETH-USD") == "ETH"
    assert dp.base_asset("DOGEUSDT") == "DOGE"


class FakeCaps:
    """Stands in for CoinGeckoMarketCaps with a fixed earliest date."""

    def __init__(self, earliest, caps_by_symbol):
        self._earliest = earliest
        self.caps = caps_by_symbol

    def earliest_available(self):
        return self._earliest

    def market_caps(self, symbol, start, end):
        return self.caps.get(symbol)


def binance_frame():
    idx = pd.date_range("2024-01-01", periods=4)
    frames = {
        s: pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": [10.0, 11, 12, 13], "Volume": 2.0}, index=idx)
        for s in ["BTCUSDT", "ETHUSDT"]
    }
    return dp.combine_frames(frames)


def test_binance_uses_real_caps_inside_window_and_estimate_before():
    idx = pd.date_range("2024-01-03", periods=2)
    caps = FakeCaps(pd.Timestamp("2024-01-03"), {
        "BTCUSDT": pd.Series([1e12, 1.1e12], index=idx),
        "ETHUSDT": pd.Series([4e11, 4.1e11], index=idx),
    })
    p = dp.BinanceProvider(["BTCUSDT", "ETHUSDT"], "2024-01-01", "2024-01-05", market_caps=caps)
    data = p.calculate_market_cap(binance_frame())
    assert data[("BTCUSDT", "MarketCap")].tolist() == [20.0, 22.0, 1e12, 1.1e12]
    assert data[("ETHUSDT", "MarketCap")].tolist() == [20.0, 22.0, 4e11, 4.1e11]
    assert p.market_cap_is_estimate  # part of the range is an estimate


def test_binance_leaves_gap_when_coin_has_no_real_cap():
    idx = pd.date_range("2024-01-01", periods=4)
    caps = FakeCaps(None, {"BTCUSDT": pd.Series([1e12] * 4, index=idx)})
    p = dp.BinanceProvider(["BTCUSDT", "ETHUSDT"], "2024-01-01", "2024-01-05", market_caps=caps)
    data = p.calculate_market_cap(binance_frame())
    assert data[("BTCUSDT", "MarketCap")].tolist() == [1e12] * 4
    assert data[("ETHUSDT", "MarketCap")].isna().all()
    assert not p.market_cap_is_estimate


def test_coingecko_clamps_demo_history_and_uses_daily_points(monkeypatch):
    calls = []
    day = 86_400_000
    t0 = int(pd.Timestamp("2026-06-01").timestamp() * 1000)
    payload = {"market_caps": [[t0 + i * day, 100.0 + i] for i in range(200)]}
    monkeypatch.setattr(dp, "http_get_json", fake_http({"market_chart/range": payload}, calls))
    cg = dp.CoinGeckoMarketCaps(api_key="demo", pro=False)
    monkeypatch.setattr(cg, "earliest_available", lambda now=None: pd.Timestamp("2026-06-10"))

    caps = cg.market_caps("BTCUSDT", "2020-01-01", "2026-11-01")

    url, params, headers = calls[0]
    assert "/coins/bitcoin/market_chart/range" in url
    assert headers == {"x-cg-demo-api-key": "demo"}
    assert params["from"] == int(pd.Timestamp("2026-06-10", tz="UTC").timestamp())
    assert caps.index.min() == pd.Timestamp("2026-06-10")


def test_coingecko_earliest_available_is_within_a_year():
    cg = dp.CoinGeckoMarketCaps(api_key="demo", pro=False)
    now = datetime(2026, 11, 25, tzinfo=timezone.utc)
    assert cg.earliest_available(now) == pd.Timestamp("2025-11-26")
    assert dp.CoinGeckoMarketCaps(api_key="pro", pro=True).earliest_available(now) is None


def test_make_provider_defaults(monkeypatch):
    monkeypatch.delenv("STOCK_DATA_SOURCE", raising=False)
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    assert isinstance(dp.make_provider("stocks", ["AAPL"], "2024-01-01", "2024-02-01"), dp.YFinanceProvider)

    monkeypatch.setenv("FMP_API_KEY", "k")
    assert isinstance(dp.make_provider("stocks", ["AAPL"], "2024-01-01", "2024-02-01"), dp.FMPProvider)

    crypto = dp.make_provider("crypto", ["BTCUSDT"], "2024-01-01", "2024-02-01", source="yfinance")
    assert crypto.tickers == ["BTC-USD"]

    with pytest.raises(ValueError):
        dp.make_provider("stocks", ["AAPL"], "2024-01-01", "2024-02-01", source="nope")


def test_missing_key_gives_helpful_error(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    monkeypatch.setattr("config.load_dotenv", lambda *a, **k: None, raising=False)
    with pytest.raises(RuntimeError, match="FMP_API_KEY"):
        dp.FMPProvider(["AAPL"])


def test_market_works_with_new_provider(monkeypatch):
    """The backtester's Market class accepts the new providers unchanged."""
    from backtesting import Market

    prices = [{"date": f"2024-01-0{d}", "adjOpen": 1, "adjHigh": 1, "adjLow": 1, "adjClose": d, "volume": 1} for d in (2, 3, 4)]
    caps = [{"date": "2024-01-02", "marketCap": 5.0}]
    monkeypatch.setattr(dp, "http_get_json", fake_http({"dividend-adjusted": prices, "market-capitalization": caps}))
    market = Market({"yfinance": dp.FMPProvider(["AAPL", "MSFT"], "2024-01-01", "2024-01-05", api_key="k")})
    row = market.get_data_on(pd.Timestamp("2024-01-03"))["yfinance"]
    assert row[("AAPL", "Close")] == 3
    assert market.get_data_until(pd.Timestamp("2024-01-04"))["yfinance"]["MSFT"]["MarketCap"].iloc[-1] == 5.0
