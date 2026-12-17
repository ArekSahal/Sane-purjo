# mad-purjo

## Strategy app

A mobile web app where you describe an investment strategy in plain words, Claude
turns it into exact rules, and the app backtests it, gives you each day's
recommendation and runs paper portfolios that follow it. Markets: US stocks,
Swedish stocks and crypto.

- `web/`: the app (static, served by GitHub Pages)
- `supabase/`: database tables and the Edge Functions that call Claude
- `engine/`: the rule engine, backtests, recommendations and paper trading, run daily by GitHub Actions

Setup and the secrets it needs: [docs/SETUP.md](docs/SETUP.md).

The sections below describe the older code-based backtester in `src/`.

## Strategy Development Guide

### Strategy Function Structure
A strategy function should accept three parameters:
- `current_date`: The current date being processed in the backtest
- `get_market_data`: A function that returns historical market data up to the current date
- `get_portfolio_data`: A function that returns current portfolio holdings

### Available Data

#### Market Data (`get_market_data`)
Returns a dictionary of DataFrames for each exchange, containing:
- Open, High, Low, Close prices
- Volume
- MarketCap

Example usage:
```python
market_data = get_market_data(current_date)
# Access binance data
binance_data = market_data['binance']
# Access yfinance data
yfinance_data = market_data['yfinance']
```

#### Portfolio Data (`get_portfolio_data`)
Returns a list of dictionaries containing current holdings:
```python
[
    {"ticker": "BTCUSDT", "amount": 1.5},
    {"ticker": "MSFT", "amount": 100},
    {"ticker": "cash", "amount": 50000}
]
```

### Data Structure Details

#### Data Sources

Market data comes from `src/data_providers.py`. Pick sources in `.env` (see `.env.example`):

| Market key | Setting | Options | Market cap |
|---|---|---|---|
| `yfinance` (stocks) | `STOCK_DATA_SOURCE` | `fmp` (default when `FMP_API_KEY` is set), `tiingo`, `yfinance` | Real with FMP; estimate otherwise |
| `binance` (crypto) | `CRYPTO_DATA_SOURCE` | `binance` (prices) + CoinGecko (caps), `yfinance` | Real from CoinGecko for the last 365 days on the free key |

The market keys stay `yfinance` and `binance` whatever the source, so existing strategies keep working.
Prices are adjusted for splits and dividends. API responses are cached in `.cache/market_data` for 12 hours.

#### Columns

Every ticker has `Open`, `High`, `Low`, `Close`, `Volume` and `MarketCap`.

`MarketCap` is real market capitalisation when the source has it. Otherwise it is an
estimate (Volume x Close, i.e. traded value) and `provider.market_cap_is_estimate` is `True`.
With a free CoinGecko key, crypto dates older than 365 days use the estimate for every coin.
A coin CoinGecko can't match gets `NaN`, so use `.dropna()` before ranking.

Example of safe data access:
```python
def safe_data_access(current_date, get_market_data, get_portfolio_data):
    market_data = get_market_data(current_date)
    
    # For Binance data (price only)
    binance_price = market_data['binance']['BTCUSDT']['Close']
    
    # For YFinance data (includes volume and market cap)
    if 'yfinance' in market_data:
        stock_volume = market_data['yfinance']['AAPL']['Volume']
        stock_mcap = market_data['yfinance']['AAPL']['MarketCap']
```

### Strategy Output
Strategies should return a list of Order objects. Each order should specify:
- market: The exchange ('binance' or 'yfinance')
- ticker: The asset to trade
- type_of_order: 'buy' or 'sell'
- amount: Quantity to trade
- date: Current processing date

### Example Strategies

#### Simple Buy and Hold
```python
def buy_and_hold_strategy(current_date, get_market_data, get_portfolio_data):
    orders = []
    portfolio = get_portfolio_data()
    cash = next((item['amount'] for item in portfolio if item['ticker'] == 'cash'), 0)
    
    if cash > 0:
        orders.append(Order(
            market='binance',
            ticker='BTCUSDT',
            type_of_order='buy',
            amount=cash/2,
            date=current_date
        ))
    
    return orders
```

#### Market Cap Based Strategy
```python
def market_cap_strategy(current_date, get_market_data, get_portfolio_data):
    orders = []
    market_data = get_market_data(current_date)
    
    # Find largest market cap assets
    market_caps = {}
    for exchange, data in market_data.items():
        for ticker in data.columns.levels[0]:
            if 'MarketCap' in data[ticker].columns:
                market_caps[ticker] = data[ticker]['MarketCap'].iloc[-1]
    
    # Sort by market cap and get top 3
    top_tickers = sorted(market_caps.items(), key=lambda x: x[1], reverse=True)[:3]
    
    # Generate orders based on top market caps
    portfolio = get_portfolio_data()
    cash = next((item['amount'] for item in portfolio if item['ticker'] == 'cash'), 0)
    
    if cash > 0:
        for ticker, _ in top_tickers:
            market = 'binance' if 'USDT' in ticker else 'yfinance'
            orders.append(Order(
                market=market,
                ticker=ticker,
                type_of_order='buy',
                amount=cash/3,
                date=current_date
            ))
    
    return orders
```

### Running a Backtest
```python
# Define providers
providers = {
    "binance": BinanceProvider(
        tickers=["BTCUSDT", "ETHUSDT"],
        start_date="2023-01-01",
        end_date="2023-12-31"
    ),
    "yfinance": YFinanceProvider(
        tickers=["MSFT", "GOOGL"],
        start_date="2023-01-01",
        end_date="2023-12-31"
    )
}

# Create and run backtest
strategy = Strategy(strategy_function=market_cap_strategy, providers=providers)
backtest = Backtest(
    strategy,
    start_date="2023-02-01",
    end_date="2023-12-31",
    print_orders=True
)
backtest.run()
```

## Paper Trading

`src/papper_trading.py` runs one stored strategy (a row in `d_models`) once a day against a simulated portfolio. **It never places real orders**; exchanges are only used to read prices.

Each run loads the latest paper snapshot (or starts from `--starting-cash`, default 1000), asks the strategy for orders, fills them at the latest close, and writes the fills to `f_portfolio_transaction` and the new holdings to `f_portfolio_value`. Paper rows use `backtesting = false`, so they never mix with backtest rows.

```bash
cd src
python papper_trading.py --list                       # show stored models
python papper_trading.py --model my_model --dry-run   # print orders only
python papper_trading.py --model my_model             # run and save today's snapshot
python papper_trading.py --model my_model --force     # redo today from yesterday's snapshot
```

A second run on the same day is skipped. Tickers default to the same set as `model_runner.py`; change them with `--binance-tickers` and `--yfinance-tickers`.

To run it daily on GitHub, add the `SUPABASE_URL` and `SUPABASE_KEY` secrets and a `PAPER_MODEL` variable (see `.github/workflows/paper-trading.yml`).

Tests: `python -m pytest tests` (offline, no network).

## Strategy builder (web, no code)

Build and backtest a strategy from the browser: pick assets, choose a rule template
(moving-average crossover, periodic rebalancing or market-cap weighting), set its
parameters, and compare return, max drawdown and Sharpe ratio with an equal-weight
buy-and-hold of the same assets.

```bash
pip install -r requirements.txt
cd backend && python app.py          # then open http://localhost:8000/builder
```

Prices come from Yahoo Finance. To try it without internet, start the server with
`MAD_PURJO_DEMO_DATA=1`, which uses made-up prices. The templates live in
`src/strategy_templates.py`; tests run with `python -m pytest tests`.
