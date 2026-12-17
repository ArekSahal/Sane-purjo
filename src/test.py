from backtesting import Strategy , Backtest , Order, YFinanceProvider,BinanceProvider, make_provider
from DATABASE_API import upsert_model
import pandas as pd

import inspect
from datetime import datetime
from config import get_supabase_client
supabase_client = get_supabase_client()


def moving_averages_strategy(current_date, get_market_data, get_portfolio_data, short_window=50, long_window=200):
    buy_orders = []  # Initialize an empty list for buy orders
    sell_orders = []  # Initialize an empty list for sell orders

    # Fetch market and portfolio data with current_date
    market_data = get_market_data(current_date)['binance']  # Specify we want binance data
    portfolio_data = get_portfolio_data()  # List of dicts with portfolio holdings

    # Convert portfolio data to a more accessible structure
    holdings = {item['ticker']: item['amount'] for item in portfolio_data}
    cash = holdings.get('cash', 0)

    # List of tickers to apply the strategy
    tickers = market_data.columns.get_level_values(0).unique()

    for ticker in tickers:
        # Calculate the short and long moving averages
        sma = market_data[ticker, 'Close'].rolling(window=short_window, min_periods=1).mean()
        lma = market_data[ticker, 'Close'].rolling(window=long_window, min_periods=1).mean()

        # Determine if we should generate a buy or sell signal
        if sma[-2] < lma[-2] and sma[-1] > lma[-1]:  # Golden cross
            # Buy logic, simplified to a fixed amount
            amount_to_buy = 10
            buy_orders.append(Order('binance', ticker, 'buy', amount_to_buy, current_date))
        elif sma[-2] > lma[-2] and sma[-1] < lma[-1] and holdings.get(ticker, 0) > 0:  # Death cross and we hold the stock
            # Sell logic, simplified to sell all holdings of the ticker
            amount_to_sell = holdings[ticker]
            sell_orders.append(Order('binance', ticker, 'sell', amount_to_sell, current_date))

    # Portfolio balancing step
    # Calculate total portfolio value and target allocation per position
    total_value = cash
    for ticker in tickers:
        if ticker in holdings:
            total_value += holdings[ticker] * market_data[ticker, 'Close'][-1]

    # Target 10% of portfolio per position, never exceeding 5 positions
    target_allocation = total_value * 0.10
    
    # Balance existing positions that weren't affected by MA signals
    for ticker in tickers:
        # Skip if we already have orders for this ticker
        if any(order.ticker == ticker for order in (buy_orders + sell_orders)):
            continue

        current_amount = holdings.get(ticker, 0)
        if current_amount > 0:
            current_value = current_amount * market_data[ticker, 'Close'][-1]
            
            # If position is too large, reduce it
            if current_value > target_allocation * 1.1:  # 10% tolerance
                excess_value = current_value - target_allocation
                amount_to_sell = int(excess_value / market_data[ticker, 'Close'][-1])
                if amount_to_sell > 0:
                    sell_orders.append(Order('binance', ticker, 'sell', 
                                          amount_to_sell, current_date))
            # If position is too small, increase it
            elif current_value < target_allocation * 0.9:  # 10% tolerance
                shortfall_value = target_allocation - current_value
                amount_to_buy = int(shortfall_value / market_data[ticker, 'Close'][-1])
                if amount_to_buy > 0:
                    buy_orders.append(Order('binance', ticker, 'buy', 
                                         amount_to_buy, current_date))

    # Ensure sell orders are executed before buy orders
    orders = sell_orders + buy_orders

    return orders

def largest_market_cap_strategy(current_date,get_market_data, get_portfolio_data):

    top_x=2
        # Fetch the market data for the current day, including market caps
    # Fetch the market data for the current day, including market caps
    current_market_data = get_market_data(current_date)['yfinance']
    portfolio_data = get_portfolio_data()
    
    # Convert portfolio data into a dictionary and find available cash
    portfolio_dict = {holding['ticker']: holding['amount'] for holding in portfolio_data if holding['ticker'] != 'cash'}
    available_cash = next((holding['amount'] for holding in portfolio_data if holding['ticker'] == 'cash'), 0)
    print(current_market_data)
    # Determine top x tickers by market cap
    ticker_market_caps = [(ticker, current_market_data[ticker]['MarketCap'].iloc[-1])
                          for ticker in current_market_data.columns.levels[0]
                          if ticker != 'cash' and 'MarketCap' in current_market_data[ticker].columns]
    ticker_market_caps.sort(key=lambda x: x[1], reverse=True)
    top_x_tickers = [ticker for ticker, _ in ticker_market_caps[:top_x]]
    
    # Determine the total value of the portfolio (including cash)
    total_portfolio_value = available_cash + sum(portfolio_dict[ticker] * current_market_data[ticker]['Close'].iloc[-1] for ticker in portfolio_dict)
    
    # Calculate target allocation per position
    target_allocation_per_position = total_portfolio_value / top_x
    
    sell_orders = []
    buy_orders = []
    order_date = current_market_data.index[-1]
    
    # Generate sell orders for holdings not in the top x or to adjust overrepresented holdings
    for ticker, amount in portfolio_dict.items():
        close_price = current_market_data[ticker]['Close'].iloc[-1] if ticker in current_market_data.columns.levels[0] else 0
        current_value = amount * close_price
        
        if ticker not in top_x_tickers or current_value > target_allocation_per_position:
            sell_amount = int((current_value - target_allocation_per_position) / close_price) if ticker in top_x_tickers else amount
            if sell_amount > 0:
                sell_orders.append(Order(ticker, 'sell', sell_amount, order_date))
                available_cash += sell_amount * close_price  # Update available cash assuming the sell order is executed
                
    # Generate buy orders for underrepresented holdings in the top x
    for ticker in top_x_tickers:
        close_price = current_market_data[ticker]['Close'].iloc[-1]
        current_value = portfolio_dict.get(ticker, 0) * close_price
        
        if current_value < target_allocation_per_position and available_cash > 0:
            buy_amount = int((target_allocation_per_position - current_value) / close_price)
            if buy_amount > 0:
                buy_orders.append(Order(ticker, 'buy', buy_amount, order_date))
                available_cash -= buy_amount * close_price  # Update available cash assuming the buy order is executed
    
    # Combine sell and buy orders, with sell orders first
    orders = sell_orders + buy_orders
    
    # This strategy assumes perfect liquidity and ignores transaction costs.
    return orders

def largest_market_cap_strategy_binance(current_date,get_market_data, get_portfolio_data):

    top_x=4
        # Fetch the market data for the current day, including market caps
    # Fetch the market data for the current day, including market caps
    current_market_data = get_market_data(current_date)['binance']
    portfolio_data = get_portfolio_data()
    
    # Convert portfolio data into a dictionary and find available cash
    portfolio_dict = {holding['ticker']: holding['amount'] for holding in portfolio_data if holding['ticker'] != 'cash'}
    available_cash = next((holding['amount'] for holding in portfolio_data if holding['ticker'] == 'cash'), 0)
    #print(current_market_data)
    # Determine top x tickers by market cap
    ticker_market_caps = [(ticker, current_market_data[ticker]['MarketCap'].iloc[-1])
                          for ticker in current_market_data.columns.levels[0]
                          if ticker != 'cash' and 'MarketCap' in current_market_data[ticker].columns]
    ticker_market_caps.sort(key=lambda x: x[1], reverse=True)
    top_x_tickers = [ticker for ticker, _ in ticker_market_caps[:top_x]]
    
    # Determine the total value of the portfolio (including cash)
    total_portfolio_value = available_cash + sum(portfolio_dict[ticker] * current_market_data[ticker]['Close'].iloc[-1] for ticker in portfolio_dict)
    
    # Calculate target allocation per position
    target_allocation_per_position = total_portfolio_value / top_x
    
    sell_orders = []
    buy_orders = []
    order_date = current_market_data.index[-1]
    
    # Generate sell orders for holdings not in the top x or to adjust overrepresented holdings
    for ticker, amount in portfolio_dict.items():
        close_price = current_market_data[ticker]['Close'].iloc[-1] if ticker in current_market_data.columns.levels[0] else 0
        current_value = amount * close_price
        
        if ticker not in top_x_tickers or current_value > target_allocation_per_position:
            sell_amount = (current_value - target_allocation_per_position) / close_price if ticker in top_x_tickers else amount
            if sell_amount > 0:
                sell_orders.append(Order('binance', ticker, 'sell', sell_amount, order_date))
                available_cash += sell_amount * close_price
                
    # Generate buy orders for underrepresented holdings in the top x
    for ticker in top_x_tickers:
        close_price = current_market_data[ticker]['Close'].iloc[-1]
        current_value = portfolio_dict.get(ticker, 0) * close_price
        
        if current_value < target_allocation_per_position and available_cash > 0:
            buy_amount = (target_allocation_per_position - current_value) / close_price
            if buy_amount > 0:
                buy_orders.append(Order('binance', ticker, 'buy', buy_amount, order_date))
                available_cash -= buy_amount * close_price
    
    # Combine sell and buy orders, with sell orders first
    orders = sell_orders + buy_orders
    
    # This strategy assumes perfect liquidity and ignores transaction costs.
    return orders

def largest_market_cap_strategy_mixed_market(current_date,get_market_data, get_portfolio_data):

    top_x=3
        # Fetch the market data for the current day, including market caps
    # Fetch the market data for the current day, including market caps
    current_market_data = get_market_data(current_date)
    markets = {'BTCUSDT':'binance','ETHUSDT':'binance','MSFT':'yfinance','GOOGL':'yfinance'}
    current_market_data = pd.concat(current_market_data.values(), axis=1)

    print(current_market_data)
    portfolio_data = get_portfolio_data()
    
    # Convert portfolio data into a dictionary and find available cash
    portfolio_dict = {holding['ticker']: holding['amount'] for holding in portfolio_data if holding['ticker'] != 'cash'}
    available_cash = next((holding['amount'] for holding in portfolio_data if holding['ticker'] == 'cash'), 0)
    #print(current_market_data)
    # Determine top x tickers by market cap
    ticker_market_caps = [(ticker, current_market_data[ticker]['MarketCap'].iloc[-1])
                          for ticker in current_market_data.columns.levels[0]
                          if ticker != 'cash' and 'MarketCap' in current_market_data[ticker].columns]
    ticker_market_caps.sort(key=lambda x: x[1], reverse=True)
    top_x_tickers = [ticker for ticker, _ in ticker_market_caps[:top_x]]
    print(ticker_market_caps)
    #print(current_market_data.index[-1])
    #print(top_x_tickers)
    # Determine the total value of the portfolio (including cash)
    total_portfolio_value = available_cash + sum(portfolio_dict[ticker] * current_market_data[ticker]['Close'].iloc[-1] for ticker in portfolio_dict)
    
    # Calculate target allocation per position
    target_allocation_per_position = total_portfolio_value / top_x
    
    sell_orders = []
    buy_orders = []
    order_date = current_market_data.index[-1]
    
    # Generate sell orders for holdings not in the top x or to adjust overrepresented holdings
    for ticker, amount in portfolio_dict.items():
        close_price = current_market_data[ticker]['Close'].iloc[-1] if ticker in current_market_data.columns.levels[0] else 0
        current_value = amount * close_price
        
        if ticker not in top_x_tickers or current_value > target_allocation_per_position:
            print(f"generating sell order for {ticker}")
            print(f"current top 3 tickers are {top_x_tickers}")
            print(f"we are holding {current_value}")
            print(f"targeted holding is {target_allocation_per_position}")
            sell_amount = int((current_value - target_allocation_per_position) / close_price) if ticker in top_x_tickers else amount
            print(f"we are selling {sell_amount*close_price}")
            if sell_amount > 0:
                sell_orders.append(Order(markets[ticker],ticker, 'sell', sell_amount, order_date))
                available_cash += sell_amount * close_price  # Update available cash assuming the sell order is executed
                
    # Generate buy orders for underrepresented holdings in the top x
    for ticker in top_x_tickers:
        close_price = current_market_data[ticker]['Close'].iloc[-1]
        current_value = portfolio_dict.get(ticker, 0) * close_price
        
        if current_value < target_allocation_per_position and available_cash > 0:
            buy_amount = int((target_allocation_per_position - current_value) / close_price)
            if buy_amount > 0:
                buy_orders.append(Order(markets[ticker],ticker, 'buy', buy_amount, order_date))
                available_cash -= buy_amount * close_price  # Update available cash assuming the buy order is executed
    
    # Combine sell and buy orders, with sell orders first
    orders = sell_orders + buy_orders
    
    # This strategy assumes perfect liquidity and ignores transaction costs.
    return orders

def btc_min_max(current_date, get_market_data, get_portfolio_data):
    """
    BTC trading strategy based on trend lines and min-max analysis.
    Modified for balanced buy/sell signals.
    
    Strategy rules:
    1. Uses a trend line (20-day MA) for signals
    2. Uses short MA (8-day) for entry/exit signals
    3. Sells when trend reverses or significant drop occurs
    """
    # Strategy parameters
    TREND_LINE = 20
    SHORT_MA = 8
    MAX_INTERVAL_TREND = 2
    
    orders = []
    
    # Get market data
    market_data = get_market_data(current_date)
    btc_data = market_data['binance']['BTCUSDT']
    
    # Calculate indicators
    btc_close = btc_data['Close']
    trend_ma = btc_close.rolling(window=TREND_LINE).mean()
    short_ma = btc_close.rolling(window=SHORT_MA).mean()
    
    # Get current portfolio
    portfolio = get_portfolio_data()
    btc_holding = next((item['amount'] for item in portfolio if item['ticker'] == 'BTCUSDT'), 0)
    cash = next((item['amount'] for item in portfolio if item['ticker'] == 'cash'), 0)
    
    # Check if we have enough data
    if len(btc_close) >= TREND_LINE:
        current_price = btc_close.iloc[-1]
        current_trend_ma = trend_ma.iloc[-1]
        current_short_ma = short_ma.iloc[-1]
        
        # Check recent price range
        recent_prices = btc_close.iloc[-MAX_INTERVAL_TREND:]
        price_range_max = recent_prices.max()
        price_range_min = recent_prices.min()
        
        # Buy conditions remain the same
        should_buy = (
            current_price > current_trend_ma and
            (
                current_price > current_short_ma or
                (current_price > price_range_max * 0.99)
            )
        )
        
        # Modified sell conditions - more sensitive to downtrends
        should_sell = (
            # Sell if price drops below either MA
            (current_price < current_trend_ma and current_price < current_short_ma) or
            # Sell if price drops significantly from recent high
            (current_price < price_range_max * 0.97) or
            # Sell if short MA crosses below trend MA
            (current_short_ma < current_trend_ma)
        )
        
        # Generate orders
        if should_buy and cash > 0:
            amount = (cash * 0.3) / current_price
            orders.append(Order('binance', 'BTCUSDT', 'buy', amount, current_date))
            
        elif should_sell and btc_holding > 0:
            # Sell entire position when sell signal occurs
            orders.append(Order('binance', 'BTCUSDT', 'sell', btc_holding, current_date))
    
    return orders

def btc_eth_pairs_strategy(current_date, get_market_data, get_portfolio_data):
    """
    Pairs trading strategy for BTC and ETH based on their price ratio.
    
    Strategy rules:
    1. Calculate the ratio of BTC/ETH prices
    2. Calculate the moving average and standard deviation of this ratio
    3. When ratio deviates significantly from mean:
       - If ratio is too high: Sell BTC and buy ETH
       - If ratio is too low: Buy BTC and sell ETH
    4. Close positions when ratio returns to mean
    """
    # Strategy parameters
    LOOKBACK_PERIOD = 60  # Days to calculate moving average
    ENTRY_THRESHOLD = 0.01  # Standard deviations for entry
    EXIT_THRESHOLD = 0.005   # Standard deviations for exit
    POSITION_SIZE = 0.2    # Portion of available capital to use per trade
    
    orders = []
    
    # Get market data
    market_data = get_market_data(current_date)['binance']
    portfolio = get_portfolio_data()
    
    # Get current holdings
    btc_holding = next((item['amount'] for item in portfolio if item['ticker'] == 'BTCUSDT'), 0)
    eth_holding = next((item['amount'] for item in portfolio if item['ticker'] == 'ETHUSDT'), 0)
    cash = next((item['amount'] for item in portfolio if item['ticker'] == 'cash'), 0)
    
    # Calculate price ratio
    btc_prices = market_data['BTCUSDT']['Close']
    eth_prices = market_data['ETHUSDT']['Close']
    price_ratio = btc_prices / eth_prices
    
    # Calculate moving average and standard deviation
    ratio_ma = price_ratio.rolling(window=LOOKBACK_PERIOD).mean()
    ratio_std = price_ratio.rolling(window=LOOKBACK_PERIOD).std()
    
    # Check if we have enough data
    if len(price_ratio) >= LOOKBACK_PERIOD:
        current_ratio = price_ratio.iloc[-1]
        current_ma = ratio_ma.iloc[-1]
        current_std = ratio_std.iloc[-1]
        
        # Calculate z-score
        z_score = (current_ratio - current_ma) / current_std
        
        # Current prices
        btc_price = btc_prices.iloc[-1]
        eth_price = eth_prices.iloc[-1]
        
        # Trading logic
        if abs(z_score) > ENTRY_THRESHOLD:
            if z_score > 0:  # BTC is relatively expensive
                # Sell BTC, Buy ETH
                if btc_holding > 0:
                    # Calculate trade amounts
                    btc_sell_amount = btc_holding * POSITION_SIZE
                    eth_buy_value = btc_sell_amount * btc_price
                    eth_buy_amount = eth_buy_value / eth_price
                    
                    orders.extend([
                        Order('binance', 'BTCUSDT', 'sell', btc_sell_amount, current_date),
                        Order('binance', 'ETHUSDT', 'buy', eth_buy_amount, current_date)
                    ])
            
            else:  # ETH is relatively expensive
                # Buy BTC, Sell ETH
                if eth_holding > 0:
                    # Calculate trade amounts
                    eth_sell_amount = eth_holding * POSITION_SIZE
                    btc_buy_value = eth_sell_amount * eth_price
                    btc_buy_amount = btc_buy_value / btc_price
                    
                    orders.extend([
                        Order('binance', 'ETHUSDT', 'sell', eth_sell_amount, current_date),
                        Order('binance', 'BTCUSDT', 'buy', btc_buy_amount, current_date)
                    ])
        
        # Exit positions if ratio returns to normal
        elif abs(z_score) < EXIT_THRESHOLD:
            if btc_holding > 0:
                orders.append(Order('binance', 'BTCUSDT', 'sell', btc_holding, current_date))
            if eth_holding > 0:
                orders.append(Order('binance', 'ETHUSDT', 'sell', eth_holding, current_date))
    
    return orders

tickers = [
    "AAPL",  # Apple
    "MSFT",  # Microsoft
    "AMZN",  # Amazon
    "GOOGL", # Alphabet (Google)
    "META",    # Meta Platforms (Facebook)
    "TSLA",  # Tesla
    "V",     # Visa
    "JNJ",   # Johnson & Johnson
    "WMT",   # Walmart
    "PG",    # Procter & Gamble
    "NVDA",  # Nvidia
    "MA",    # Mastercard
    "HD",    # Home Depot
    "DIS",   # Disney
    "BAC",   # Bank of America
    "XOM",   # Exxon Mobil
    "KO",    # Coca-Cola
    "PFE",   # Pfizer
    "NFLX",  # Netflix
    "ORCL",  # Oracle
    "INTC",  # Intel
    "CSCO",  # Cisco Systems
    "CMCSA", # Comcast
    "PEP",   # PepsiCo
    ]

#tickers = ["AAPL", "MSFT","NFLX"]

bin_provider = make_provider(
        "crypto",
        tickers=[
            "BTCUSDT",    # Bitcoin
            "ETHUSDT",    # Ethereum
            "BNBUSDT",    # Binance Coin
            "SOLUSDT",    # Solana
            "ADAUSDT",    # Cardano
            "DOGEUSDT",   # Dogecoin
            "DOTUSDT",    # Polkadot
            "MATICUSDT",  # Polygon
            "LINKUSDT",   # Chainlink
            "AVAXUSDT",   # Avalanche
            "XRPUSDT",    # Ripple
            "UNIUSDT",    # Uniswap
            "ATOMUSDT",   # Cosmos
            "LTCUSDT",    # Litecoin
        ],
        start_date="2023-01-01",
        end_date="2025-12-31"
)
yfin_provider = make_provider(
        "stocks",
        tickers=["MSFT","GOOGL"],
        start_date="2023-01-01",
        end_date="2025-12-31"
)

    
providers = {
        "binance": bin_provider,
        #"yfinance": yfin_provider
}

implemetn_strategy = moving_averages_strategy

strategy = Strategy(strategy_function=implemetn_strategy, providers=providers)
upsert_model(supabase_client, implemetn_strategy.__name__, None, inspect.getsource(implemetn_strategy), datetime.now().date(), datetime.now().date())
#supabase_client.close()
backtest = Backtest(strategy,start_date="2024-01-01",end_date="2025-03-01", print_orders=False,insert_db=True)

backtest.run()
print("Done")

#Add code to also score model backtest upsert_model(conn, 'largest_market_cap_strategy', SCORE, inspect.getsource(largest_market_cap_strategy), datetime.now().date(), datetime.now().date())