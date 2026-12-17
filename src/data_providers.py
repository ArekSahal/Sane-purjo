"""Market data providers behind one interface, so sources can be swapped.

Every provider returns the same shape: a DataFrame indexed by date (tz-naive,
midnight) with MultiIndex columns ``(ticker, field)``, where field is one of
Open, High, Low, Close, Volume and, after ``calculate_market_cap``, MarketCap.
Prices are adjusted for splits and dividends wherever the source supports it.

Choosing a source
-----------------
Use ``make_provider("stocks", tickers, start, end)`` or
``make_provider("crypto", ...)`` and set the source in ``.env``:

    STOCK_DATA_SOURCE=fmp | tiingo | yfinance
    CRYPTO_DATA_SOURCE=binance | yfinance

Defaults: stocks use FMP when FMP_API_KEY is set, otherwise Yahoo; crypto uses
Binance prices with CoinGecko market caps.

Market cap
----------
* FMP: real daily market cap from /historical-market-capitalization.
* Binance: real market cap from CoinGecko. The free Demo key only reaches back
  365 days; earlier dates fall back to the traded-value estimate (Volume x Close)
  for every coin, so rankings on one date always compare like with like.
* Tiingo and Yahoo: no free market cap, so MarketCap is the traded-value
  estimate. ``provider.market_cap_is_estimate`` tells you which you got.
"""
import hashlib
import json
import logging
import os
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)

PRICE_FIELDS = ["Open", "High", "Low", "Close", "Volume"]

# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

_CACHE_TTL_SECONDS = int(os.getenv("MARKET_DATA_CACHE_TTL", str(12 * 3600)))


def _cache_dir():
    configured = os.getenv("MARKET_DATA_CACHE_DIR")
    if configured == "0":
        return None
    return Path(configured) if configured else Path(__file__).resolve().parent.parent / ".cache" / "market_data"


def http_get_json(url, params=None, headers=None, retries=3, cache_key_params=None):
    """GET a JSON endpoint with a small retry on rate limits and an on-disk cache.

    The cache key never includes API keys: pass the non-secret params in
    ``cache_key_params`` (defaults to ``params``).
    """
    key_material = json.dumps([url, cache_key_params if cache_key_params is not None else params], sort_keys=True, default=str)
    cache_dir = _cache_dir()
    cache_file = cache_dir / (hashlib.sha256(key_material.encode()).hexdigest() + ".json") if cache_dir else None
    if cache_file and cache_file.exists() and time.time() - cache_file.stat().st_mtime < _CACHE_TTL_SECONDS:
        return json.loads(cache_file.read_text())

    for attempt in range(retries):
        resp = requests.get(url, params=params, headers=headers, timeout=30)
        if resp.status_code == 429 and attempt < retries - 1:
            time.sleep(2 ** (attempt + 1))
            continue
        if resp.status_code >= 400:
            # Don't echo params: they can hold an API key.
            raise RuntimeError(f"{url} returned HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        if cache_file:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(payload))
        return payload
    raise RuntimeError(f"{url} kept returning HTTP 429 (rate limited)")


def _normalize_index(df):
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")]
    return df.sort_index()


def combine_frames(frames):
    """{ticker: DataFrame[fields]} -> one DataFrame with (ticker, field) columns."""
    frames = {t: _normalize_index(df) for t, df in frames.items() if df is not None and not df.empty}
    if not frames:
        return pd.DataFrame(columns=pd.MultiIndex.from_tuples([], names=[None, None]))
    combined = pd.concat(frames, axis=1)
    combined.index.name = "Date"
    return combined


def estimate_market_cap(data, tickers):
    """Traded value (Volume x Close). Only a stand-in when real caps are missing."""
    for ticker in tickers:
        if ticker in data.columns.get_level_values(0):
            data[(ticker, "MarketCap")] = data[(ticker, "Volume")] * data[(ticker, "Close")]
    return data


def _end_inclusive(end_date):
    """Callers pass yfinance-style exclusive end dates; REST APIs take inclusive ones."""
    return (pd.Timestamp(end_date) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- #
# Provider interface
# --------------------------------------------------------------------------- #

class ExchangeDataProvider(ABC):
    """Base class. Subclasses fetch prices; market cap defaults to the estimate."""

    market_cap_is_estimate = True

    def __init__(self, tickers, start_date="2023-01-01", end_date="2023-12-31"):
        self.tickers = list(tickers) if not isinstance(tickers, str) else [tickers]
        self.start_date = start_date
        self.end_date = end_date

    @abstractmethod
    def download_data(self):
        """Return prices as a (ticker, field) DataFrame."""

    def calculate_market_cap(self, data):
        return estimate_market_cap(data, self.tickers)


# --------------------------------------------------------------------------- #
# Stocks
# --------------------------------------------------------------------------- #

class YFinanceProvider(ExchangeDataProvider):
    """Yahoo Finance via yfinance. No key, unofficial, can break or rate-limit."""

    def download_data(self):
        import yfinance as yf

        data = yf.download(
            self.tickers,
            start=self.start_date,
            end=self.end_date,
            group_by="ticker",
            auto_adjust=True,
            progress=False,
        )
        if not isinstance(data.columns, pd.MultiIndex):
            data.columns = pd.MultiIndex.from_product([self.tickers, data.columns])
        frames = {t: data[t][PRICE_FIELDS].dropna(how="all") for t in self.tickers if t in data.columns.get_level_values(0)}
        return combine_frames(frames)


class FMPProvider(ExchangeDataProvider):
    """Financial Modeling Prep: adjusted daily prices and real market cap.

    Needs FMP_API_KEY. The free plan allows 250 calls a day; each ticker costs
    two calls (prices + market cap), and responses are cached on disk.
    """

    BASE_URL = "https://financialmodelingprep.com/stable"
    market_cap_is_estimate = False

    def __init__(self, tickers, start_date="2023-01-01", end_date="2023-12-31", api_key=None):
        super().__init__(tickers, start_date, end_date)
        from config import require_env

        self.api_key = api_key or require_env("FMP_API_KEY")

    def _get(self, path, symbol):
        params = {"symbol": symbol, "from": self.start_date, "to": _end_inclusive(self.end_date)}
        return http_get_json(f"{self.BASE_URL}/{path}", params={**params, "apikey": self.api_key}, cache_key_params=params)

    def download_data(self):
        frames = {}
        for ticker in self.tickers:
            try:
                rows = self._get("historical-price-eod/dividend-adjusted", ticker)
            except RuntimeError as exc:
                log.warning("FMP prices unavailable for %s: %s", ticker, exc)
                continue
            if not rows:
                log.warning("FMP returned no prices for %s", ticker)
                continue
            df = pd.DataFrame(rows).set_index("date")
            frames[ticker] = df.rename(columns={
                "adjOpen": "Open", "adjHigh": "High", "adjLow": "Low", "adjClose": "Close", "volume": "Volume",
            })[PRICE_FIELDS].astype(float)
        return combine_frames(frames)

    def calculate_market_cap(self, data):
        for ticker in self.tickers:
            if ticker not in data.columns.get_level_values(0):
                continue
            try:
                rows = self._get("historical-market-capitalization", ticker)
            except RuntimeError as exc:
                log.warning("FMP market cap unavailable for %s: %s", ticker, exc)
                rows = []
            if rows:
                caps = _normalize_index(pd.DataFrame(rows).set_index("date"))["marketCap"].astype(float)
                data[(ticker, "MarketCap")] = caps.reindex(data.index).ffill()
            else:
                data[(ticker, "MarketCap")] = float("nan")
        return data


class TiingoProvider(ExchangeDataProvider):
    """Tiingo: adjusted daily prices with long history. Needs TIINGO_API_KEY.

    Free plan: 1,000 requests a day, 50 an hour, 500 unique symbols a month.
    Market cap is a paid add-on there, so MarketCap is the traded-value estimate.
    """

    BASE_URL = "https://api.tiingo.com/tiingo/daily"

    def __init__(self, tickers, start_date="2023-01-01", end_date="2023-12-31", api_key=None):
        super().__init__(tickers, start_date, end_date)
        from config import require_env

        self.api_key = api_key or require_env("TIINGO_API_KEY")

    def download_data(self):
        frames = {}
        params = {"startDate": self.start_date, "endDate": _end_inclusive(self.end_date)}
        headers = {"Authorization": f"Token {self.api_key}", "Content-Type": "application/json"}
        for ticker in self.tickers:
            try:
                rows = http_get_json(f"{self.BASE_URL}/{ticker.lower()}/prices", params=params, headers=headers)
            except RuntimeError as exc:
                log.warning("Tiingo prices unavailable for %s: %s", ticker, exc)
                continue
            if not rows:
                continue
            df = pd.DataFrame(rows).set_index("date")
            frames[ticker] = df.rename(columns={
                "adjOpen": "Open", "adjHigh": "High", "adjLow": "Low", "adjClose": "Close", "adjVolume": "Volume",
            })[PRICE_FIELDS].astype(float)
        return combine_frames(frames)


# --------------------------------------------------------------------------- #
# Crypto
# --------------------------------------------------------------------------- #

# Binance base asset -> CoinGecko coin id, for the coins used in this repo.
# Anything else is looked up with CoinGecko's /search endpoint.
COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "BNB": "binancecoin", "SOL": "solana",
    "ADA": "cardano", "DOGE": "dogecoin", "DOT": "polkadot", "MATIC": "matic-network",
    "POL": "polygon-ecosystem-token", "LINK": "chainlink", "AVAX": "avalanche-2",
    "XRP": "ripple", "UNI": "uniswap", "ATOM": "cosmos", "LTC": "litecoin",
    "TRX": "tron", "SHIB": "shiba-inu", "XLM": "stellar", "NEAR": "near",
}
_QUOTE_ASSETS = ("USDT", "USDC", "FDUSD", "BUSD", "USD", "EUR", "BTC", "ETH")


def base_asset(symbol):
    """'BTCUSDT' -> 'BTC', 'BTC-USD' -> 'BTC'."""
    symbol = symbol.upper().replace("-", "")
    for quote in _QUOTE_ASSETS:
        if symbol.endswith(quote) and len(symbol) > len(quote):
            return symbol[: -len(quote)]
    return symbol


class CoinGeckoMarketCaps:
    """Daily market caps (USD) from CoinGecko.

    With COINGECKO_API_KEY (free Demo key) it uses the Demo API, which only
    serves the last 365 days. COINGECKO_PRO=1 switches to the paid Pro API with
    full history. Without a key it tries the keyless public API, which is
    heavily rate-limited.
    """

    def __init__(self, api_key=None, pro=None):
        self.api_key = api_key if api_key is not None else os.getenv("COINGECKO_API_KEY")
        self.pro = pro if pro is not None else os.getenv("COINGECKO_PRO") == "1"
        if self.pro:
            self.base_url, self.key_header = "https://pro-api.coingecko.com/api/v3", "x-cg-pro-api-key"
        else:
            self.base_url, self.key_header = "https://api.coingecko.com/api/v3", "x-cg-demo-api-key"

    @property
    def history_limit_days(self):
        return None if self.pro else 365

    def _headers(self):
        return {self.key_header: self.api_key} if self.api_key else {}

    def coin_id(self, symbol):
        base = base_asset(symbol)
        if base in COINGECKO_IDS:
            return COINGECKO_IDS[base]
        result = http_get_json(f"{self.base_url}/search", params={"query": base}, headers=self._headers())
        for coin in result.get("coins", []):  # already sorted by market cap rank
            if coin.get("symbol", "").upper() == base:
                return coin["id"]
        return None

    def earliest_available(self, now=None):
        if self.history_limit_days is None:
            return None
        now = now or datetime.now(timezone.utc)
        # One day of margin: the Demo API rejects ranges that touch the limit.
        return pd.Timestamp(now - timedelta(days=self.history_limit_days - 1)).tz_localize(None).normalize()

    def market_caps(self, symbol, start, end):
        """Series of daily market caps indexed by date, or None if unknown."""
        coin = self.coin_id(symbol)
        if coin is None:
            log.warning("CoinGecko has no coin matching %s", symbol)
            return None
        start, end = pd.Timestamp(start), pd.Timestamp(end)
        earliest = self.earliest_available()
        if earliest is not None:
            start = max(start, earliest)
        if start >= end:
            return None
        # Ask for at least 91 days so CoinGecko returns daily (not hourly) points.
        query_start = min(start, end - pd.Timedelta(days=91))
        if earliest is not None:
            query_start = max(query_start, earliest)
        params = {
            "vs_currency": "usd",
            "from": int(query_start.replace(tzinfo=timezone.utc).timestamp()),
            "to": int(end.replace(tzinfo=timezone.utc).timestamp()),
        }
        payload = http_get_json(f"{self.base_url}/coins/{coin}/market_chart/range", params=params, headers=self._headers())
        points = payload.get("market_caps") or []
        if not points:
            return None
        caps = pd.Series({pd.to_datetime(ts, unit="ms"): cap for ts, cap in points}, dtype=float)
        caps.index = caps.index.normalize()
        caps = caps[~caps.index.duplicated(keep="last")].sort_index()
        return caps[caps.index >= start]


class BinanceProvider(ExchangeDataProvider):
    """Binance daily klines (official, no key needed) + CoinGecko market caps."""

    def __init__(self, tickers, start_date="2023-01-01", end_date="2023-12-31", market_caps=None):
        super().__init__(tickers, start_date, end_date)
        self.market_caps = market_caps if market_caps is not None else CoinGeckoMarketCaps()
        self.market_cap_is_estimate = False

    def _klines(self, symbol):
        from binance import Client
        from config import get_binance_client

        klines = get_binance_client().get_historical_klines(symbol, Client.KLINE_INTERVAL_1DAY, self.start_date, self.end_date)
        df = pd.DataFrame(klines, columns=[
            "timestamp", "Open", "High", "Low", "Close", "Volume", "Close_time",
            "Quote_asset_vol", "Trades", "Taker_base_vol", "Taker_quote_vol", "Ignore",
        ])
        df["Date"] = pd.to_datetime(df["timestamp"], unit="ms")
        df = df.set_index("Date")[PRICE_FIELDS]
        return df.apply(pd.to_numeric, errors="coerce")

    def download_data(self):
        frames = {}
        for symbol in self.tickers:
            try:
                frames[symbol] = self._klines(symbol)
            except Exception as exc:  # binance raises several exception types
                log.warning("Binance data unavailable for %s: %s", symbol, exc)
        return combine_frames(frames)

    def calculate_market_cap(self, data):
        data = estimate_market_cap(data, self.tickers)
        if data.empty:
            return data
        start, end = data.index.min(), data.index.max()
        earliest = self.market_caps.earliest_available()
        real_from = max(start, earliest) if earliest is not None else start
        if earliest is not None and earliest > start:
            log.warning(
                "CoinGecko's free plan only covers the last 365 days: MarketCap before %s is "
                "the traded-value estimate.", real_from.date(),
            )
            self.market_cap_is_estimate = True

        window = data.index >= real_from
        for symbol in self.tickers:
            if symbol not in data.columns.get_level_values(0) or not window.any():
                continue
            try:
                caps = self.market_caps.market_caps(symbol, real_from, end)
            except RuntimeError as exc:
                log.warning("CoinGecko market cap unavailable for %s: %s", symbol, exc)
                caps = None
            col = (symbol, "MarketCap")
            if caps is None or caps.empty:
                # Leave a gap instead of mixing an estimate in with real caps.
                data.loc[window, col] = float("nan")
                continue
            data.loc[window, col] = caps.reindex(data.index[window]).ffill().values
        return data


# --------------------------------------------------------------------------- #
# Choosing a provider from config
# --------------------------------------------------------------------------- #

PROVIDERS = {
    "yfinance": YFinanceProvider,
    "fmp": FMPProvider,
    "tiingo": TiingoProvider,
    "binance": BinanceProvider,
}


def default_source(kind):
    if kind == "stocks":
        return os.getenv("STOCK_DATA_SOURCE") or ("fmp" if os.getenv("FMP_API_KEY") else "yfinance")
    if kind == "crypto":
        return os.getenv("CRYPTO_DATA_SOURCE") or "binance"
    raise ValueError(f"Unknown asset kind {kind!r}; use 'stocks' or 'crypto'")


def make_provider(kind, tickers, start_date, end_date, source=None):
    """Build the configured provider for 'stocks' or 'crypto'."""
    name = (source or default_source(kind)).lower()
    if name not in PROVIDERS:
        raise ValueError(f"Unknown data source {name!r}; choose from {sorted(PROVIDERS)}")
    if kind == "crypto" and name == "yfinance":
        tickers = [f"{base_asset(t)}-USD" for t in tickers]
    return PROVIDERS[name](tickers, start_date=start_date, end_date=end_date)
