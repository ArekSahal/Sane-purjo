"""Synthetic, offline price data shaped like YFinanceProvider output.

Used by the tests, and by the web builder when MAD_PURJO_DEMO_DATA=1 (no internet needed).
These prices are made up; never use them to judge a strategy.
"""
import numpy as np
import pandas as pd

from backtesting import ExchangeDataProvider


class FakeProvider(ExchangeDataProvider):
    """Business-day prices: each ticker gets a deterministic trend + noise.

    `paths` may map a ticker to a function f(n) -> np.array of n closes.
    """

    def __init__(self, tickers, start_date, end_date, paths=None, seed=0):
        super().__init__(tickers, start_date, end_date)
        self.paths = paths or {}
        self.seed = seed

    def download_data(self):
        idx = pd.bdate_range(self.start_date, self.end_date, inclusive="left")
        rng = np.random.default_rng(self.seed)
        frames = {}
        for i, t in enumerate(self.tickers):
            if t in self.paths:
                close = np.asarray(self.paths[t](len(idx)), dtype=float)
            else:
                drift = 0.0003 * (i + 1)
                close = 100 * np.exp(np.cumsum(drift + 0.01 * rng.standard_normal(len(idx))))
            frames[t] = pd.DataFrame({
                "Open": close, "High": close, "Low": close, "Close": close,
                "Volume": np.full(len(idx), 1000.0 * (i + 1)),
            }, index=idx)
        return pd.concat(frames, axis=1)

    def calculate_market_cap(self, data):
        for t in self.tickers:
            data[t, "MarketCap"] = data[t]["Volume"] * data[t]["Close"]
        return data
