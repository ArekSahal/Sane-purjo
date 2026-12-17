"""Market data for the app: daily closes per market and currency rates.

All three markets use free sources with no key:
* US and Swedish stocks: Yahoo Finance (via yfinance). Swedish tickers carry
  Yahoo's ".ST" suffix, e.g. "VOLV-B.ST". Set APP_US_DATA_SOURCE=fmp (and
  FMP_API_KEY) to use Financial Modeling Prep for US stocks instead.
* Crypto: Yahoo's "<COIN>-USD" pairs, which have long history and work from
  GitHub's US runners (binance.com blocks US IPs).
* Currency rates: the ECB rates from frankfurter.app, with Yahoo as fallback.

Only complete daily bars are used: anything dated today (UTC) is dropped,
because today's bar is still moving.
"""

import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

log = logging.getLogger(__name__)


def yahoo_symbol(market, ticker):
    if market == "crypto":
        return f"{ticker}-USD"
    return ticker


def today_utc():
    return pd.Timestamp(datetime.now(timezone.utc).date())


def fetch_closes(market, tickers, start, today=None):
    """Daily closes as a DataFrame (dates x tickers, spec ticker names).

    Tickers without data are simply missing from the result.
    """
    from data_providers import YFinanceProvider, make_provider

    tickers = list(dict.fromkeys(tickers))
    if not tickers:
        return pd.DataFrame()
    today = today or today_utc()
    end = (today + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    start = pd.Timestamp(start).strftime("%Y-%m-%d")
    symbols = {yahoo_symbol(market, t): t for t in tickers}

    if market == "us" and os.getenv("APP_US_DATA_SOURCE") and not any(t.startswith("^") for t in tickers):
        provider = make_provider("stocks", list(symbols), start, end, source=os.getenv("APP_US_DATA_SOURCE"))
    else:
        provider = YFinanceProvider(list(symbols), start_date=start, end_date=end)
    data = provider.download_data()
    if data is None or data.empty:
        return pd.DataFrame()

    closes = {}
    for symbol, ticker in symbols.items():
        if symbol in data.columns.get_level_values(0):
            s = data[symbol]["Close"].dropna()
            if not s.empty:
                closes[ticker] = s
    if not closes:
        return pd.DataFrame()
    df = pd.DataFrame(closes).sort_index()
    return df[df.index < today]


def fx_rate(from_ccy, to_ccy):
    """How many `to_ccy` one unit of `from_ccy` buys (latest available rate)."""
    if from_ccy == to_ccy:
        return 1.0
    try:
        resp = requests.get("https://api.frankfurter.app/latest",
                            params={"from": from_ccy, "to": to_ccy}, timeout=20)
        resp.raise_for_status()
        return float(resp.json()["rates"][to_ccy])
    except Exception as exc:  # noqa: BLE001 - any failure falls back to Yahoo
        log.warning("frankfurter.app rate %s->%s failed (%s); trying Yahoo", from_ccy, to_ccy, exc)
    import yfinance as yf

    hist = yf.Ticker(f"{from_ccy}{to_ccy}=X").history(period="10d")
    if hist.empty:
        raise RuntimeError(f"No exchange rate for {from_ccy}->{to_ccy}")
    return float(hist["Close"].dropna().iloc[-1])
