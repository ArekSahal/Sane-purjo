import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from tqdm import tqdm
from dateutil.relativedelta import relativedelta  # For handling months
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick
from DATABASE_API import upsert_portfolio_transaction,upsert_portfolio_value
from config import get_supabase_client
from strategy import Strategy, Order  # re-exported: `from backtesting import Strategy, Order` keeps working

class Backtest:
    def __init__(self, strategy,start_date="2024-01-01", end_date="2024-12-31", print_orders=False,insert_db=True,
                 initial_capital=1000, plot=True, market=None, show_progress=True):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.plot = plot
        self.show_progress = show_progress
        self.portfolio_values = None
        self._market = market  # optional pre-built Market, so several backtests can share one download
        self.start_date = start_date
        self.end_date = end_date
        self.orders_h = []
        self.market = None
        self.print_orders = print_orders
        self.insert_db = insert_db

    def plot_equity_curve(self, portfolio_values):
        # Set a sophisticated style
        plt.style.use('seaborn-darkgrid')

        # Ensure portfolio_values is sorted by date
        portfolio_values.sort_index(inplace=True)
        
        # Calculate the initial investment value
        initial_investment = portfolio_values.iloc[0]
        
        # Calculate ROI for each point in time
        roi = (portfolio_values - initial_investment) / initial_investment * 100
        
        # Plotting the ROI with enhancements
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.plot(roi.index, roi, label='ROI (%)', linewidth=2, color='royalblue')  # Thicker line and custom color
        
        # Set title and labels with increased font sizes
        ax.set_title('Return on Investment Over Time', fontsize=16, fontweight='bold')
        ax.set_xlabel('Date', fontsize=14)
        ax.set_ylabel('ROI (%)', fontsize=14)
        
        # Format the y-axis labels to show '%' sign
        ax.yaxis.set_major_formatter(mtick.PercentFormatter())

        # Customize the grid
        ax.grid(True, which='both', linestyle='--', linewidth=0.5, color='gray')
        
        # Add a legend with a slightly larger font
        ax.legend(fontsize=12)

        # Show the plot
        plt.show()

    def plot_investment_return_over_time(self, portfolio_values):
        # Create a DataFrame to hold returns for each start day
        investment_returns = pd.DataFrame(index=pd.date_range(self.start_date, self.end_date, freq='D'), columns=['Return'])

        # Calculate returns
        final_value = portfolio_values.iloc[-1]  # Final portfolio value
        for date in investment_returns.index[:-1]:  # Exclude the final day for the start
            start_value = portfolio_values.loc[date] if date in portfolio_values.index else np.nan
            if not pd.isnull(start_value):
                # Calculate return from this start date to the end date
                investment_return = (final_value - start_value) / start_value
                investment_returns.loc[date, 'Return'] = investment_return

        # Drop rows with NaN values (days where we don't have portfolio values)
        investment_returns.dropna(inplace=True)

        # Plotting
        plt.figure(figsize=(10, 6))
        # Convert the index to a NumPy array before plotting
        dates_numpy = investment_returns.index.to_numpy()
        plt.plot(dates_numpy, investment_returns['Return'] * 100, label='Return if started on this day', color='darkorange', linewidth=2)
        plt.title('Investment Return Over Time If Started on Each Day', fontsize=16, fontweight='bold')
        plt.xlabel('Start Date', fontsize=14)
        plt.ylabel('Return (%)', fontsize=14)
        plt.grid(True, which='both', linestyle='--', linewidth=0.5, color='gray')
        plt.legend(fontsize=12)
        plt.gca().yaxis.set_major_formatter(mtick.PercentFormatter())
        plt.show()

    def plot_orders_on_price_chart(self, orders):
        start = datetime.strptime(self.start_date, "%Y-%m-%d")
        end = datetime.strptime(self.end_date, "%Y-%m-%d")
        market = Market(self.strategy.providers)
        market_data = market.download_data()  # Ensure this method returns the correct data structure

        plt.figure(figsize=(14, 7))

        # Adjusted to handle MultiIndex DataFrame structure
        for ticker in market.tickers:
            # Extract Close prices for each ticker
            ticker_data = market_data[ticker]['Close'] if len(market.tickers) > 1 else market_data['Close']
            plt.plot(ticker_data.index, ticker_data, label=ticker)

            # Assuming you have adjusted your approach to include order dates
            for order in orders:
                if order.ticker == ticker:
                    # Find the corresponding date for the order
                    # This requires the Order class or the process of capturing orders to include the date
                    order_date = order.date  # Ensure this is correctly set in your order capturing logic
                    order_price = market_data[ticker]['Close'][order_date] if len(market.tickers) > 1 else market_data['Close'][order_date]
                    
                    if order.type_of_order == 'buy':
                        plt.plot(order_date, order_price, 'g^', markersize=10, label='Buy')
                    elif order.type_of_order == 'sell':
                        plt.plot(order_date, order_price, 'rv', markersize=10, label='Sell')

        plt.title('Orders on Price Chart')
        plt.xlabel('Date')
        plt.ylabel('Price')
        plt.legend()
        plt.grid(True)
        plt.show()


    def plot_dashboard(self, portfolio_values, orders):
        # Create a figure with two subplots
        fig, axs = plt.subplots(2, 1, figsize=(12, 8))

        # Plot Equity Curve on the first subplot
        axs[0].plot(portfolio_values.index, portfolio_values, label='Portfolio Value')
        axs[0].set_title('Equity Curve')
        axs[0].set_xlabel('Date')
        axs[0].set_ylabel('Portfolio Value')
        axs[0].legend()
        axs[0].grid(True)

        # Determine tickers with at least one order
        tickers_with_orders = set(order.ticker for order in orders)

        # Prepare data for Orders on Price Chart on the second subplot
        start = datetime.strptime(self.start_date, "%Y-%m-%d")
        end = datetime.strptime(self.end_date, "%Y-%m-%d")
        market = self.market
        market_data = market.download_data()  # Ensure this method returns the correct data structure

        for ticker in tickers_with_orders:
            # Extract Close prices for each ticker
            ticker_data = market_data[ticker]['Close'] if len(market.tickers) > 1 else market_data['Close']
            axs[1].plot(ticker_data.index, ticker_data, label=ticker)

            for order in orders:
                if order.ticker == ticker:
                    order_date = order.date  # Ensure this is correctly set in your order capturing logic
                    order_price = market_data[ticker]['Close'][order_date] if len(market.tickers) > 1 else market_data['Close'][order_date]

                    if order.type_of_order == 'buy':
                        axs[1].plot(order_date, order_price, 'g^', markersize=10)
                    elif order.type_of_order == 'sell':
                        axs[1].plot(order_date, order_price, 'rv', markersize=10)

        axs[1].set_title('Orders on Price Chart')
        axs[1].set_xlabel('Date')
        axs[1].set_ylabel('Price')
        axs[1].legend()
        axs[1].grid(True)

        # Adjust layout to prevent overlap
        plt.tight_layout()
        plt.show()

    def run(self):
        start = datetime.strptime(self.start_date, "%Y-%m-%d")
        end = datetime.strptime(self.end_date, "%Y-%m-%d")
        adjusted_start_date = start - relativedelta(months=3)
        market = self._market if self._market is not None else Market(self.strategy.providers)
        self.market = market
        market.current_date = adjusted_start_date
        portfolio = Portfolio(self.initial_capital, current_holding=[], print_orders=self.print_orders)

        strategy_results = []
        portfolio_values = pd.Series(index=pd.date_range(start, end), dtype=float)
        orders = []

        self.strategy.get_market_data = market.get_data_until  # Assigning function reference, not calling it
        self.strategy.get_portfolio_data = portfolio.get_holding

        # Create markets dictionary dynamically from providers
        markets = {}
        for provider_name, provider in self.strategy.providers.items():
            for ticker in provider.tickers:
                markets[ticker] = provider_name

        current_date = start
        for current_date in tqdm(pd.date_range(start, end), desc="Processing", disable=not self.show_progress):
      
            market.current_date = current_date
            # Fetch market data for the current date
            current_market_data = market.get_data_until(market.current_date)  # Now calling the function to get data
            # Debugging print statements
            orders = self.strategy.get_orders(market.current_date)
            # Pass the actual market data to place_orders
            portfolio.place_orders(orders, current_market_data)
            
            latest_total_value = portfolio.calculate_total_value(market.get_data_on(market.current_date))
            portfolio_values[current_date] = latest_total_value
            # Capture orders
            self.orders_h.extend(orders)
            #
            # INSERT TO DB
            for order in orders:
                if order.accepted =='Y':
                    if isinstance(current_market_data, pd.DataFrame):
                        # Changed from [-1] to .iloc[-1]
                        market_price = current_market_data[order.ticker]['Close'].iloc[-1]
                    else:
                        # Changed from [-1] to .iloc[-1]
                        market_price = current_market_data[order.market].get(order.ticker, {}).get('Close', 0).iloc[-1]
                    if self.insert_db:
                        upsert_portfolio_transaction(get_supabase_client(), self.strategy.strategy_function.__name__,order.date ,order.type_of_order, order.ticker,order.amount,market_price,'Backtesting')
            for holding in portfolio.get_holding():
                if holding["ticker"] != "cash":
                    if isinstance(current_market_data, pd.DataFrame):
                        market_price = current_market_data[holding["ticker"]]['Close'].iloc[-1]
                    else:
                        try:
                            market_price = current_market_data[markets[holding["ticker"]]].get(holding["ticker"], {}).get('Close', 0).iloc[-1]
                        except KeyError:
                            print(f"Warning: Could not find market data for {holding['ticker']}")
                            continue
                else:
                    market_price = 1  # cash is always worth one
                
                if self.insert_db:
                    upsert_portfolio_value(get_supabase_client(), self.strategy.strategy_function.__name__, 
                                         current_date, holding["ticker"], holding["amount"], 
                                         market_price, 'Backtesting')
        
        #self.plot_equity_curve(portfolio_values)
        self.portfolio_values = portfolio_values
        if self.plot:
            self.plot_investment_return_over_time( portfolio_values)
        #self.plot_orders_on_price_chart( self.orders_h)
        #self.plot_dashboard(portfolio_values, self.orders_h)

        return strategy_results

        






class Portfolio:
    def __init__(self, capital,current_holding=[], print_orders=False):
        self.capital = capital
        self.free_cash = capital
        self.holding = current_holding
        # holding = [{"ticker":"AAPL", "amount": 3}]
        self.holding_dict = {h['ticker']: h['amount'] for h in current_holding}
        self.print_orders = print_orders


    def calculate_total_value(self, market_data):
        total_value = self.free_cash  # Start with the free cash
        for ticker, amount in self.holding_dict.items():
            market_price = 0 #check this
            # Search for the ticker in each provider's Series
            for exchange, series in market_data.items():
                try:
                    # Assuming your multi-ticker Series has a MultiIndex (ticker, attribute)
                    market_price = series[(ticker, 'Close')]
                    break  # use the first found price
                except (KeyError, TypeError):
                    print(f"issue getting market price for {ticker}")
                    continue
            total_value += market_price * amount
        return total_value

    def get_tickers(self):
        return list(self.holding_dict.keys())
    
    def get_holding(self):
        # Convert holding_dict back to list format if needed elsewhere
        li = [{"ticker": ticker, "amount": amount} for ticker, amount in self.holding_dict.items()]
        li.append({"ticker": "cash", "amount": self.free_cash})
        return li

    def get_capital(self):
        return self.capital
    def get_cash(self):
        return self.free_cash

    def place_orders(self, orders, market_data):
        vis = self.print_orders
        
        def process_orders_list(orders_list, md_dict):
            for order in orders_list:
                ticker = order.ticker
                amount = order.amount
                
                market_price = 9999999999999 # default to catch issues
                # Fetch market price from md_source.
                for exchange, md_source in md_dict.items():
                    try:
                        # Changed from [-1] to .iloc[-1]
                        market_price = md_source[ticker]['Close'].iloc[-1]
                        break  # Stop searching if found
                    except Exception:
                        continue  # Try the next exchange
                
                if order.type_of_order == 'buy':
                    cost = market_price * amount
                    if self.free_cash >= cost:
                        # Update holding for the ticker.
                        self.holding_dict[ticker] = self.holding_dict.get(ticker, 0) + amount
                        self.free_cash -= cost
                        order.accepted = 'Y'
                        if vis:
                            print(f"Bought {amount} shares of {ticker} for a price of {cost}")
                    else:
                        if vis:
                            print(f"Not enough cash to place order for {ticker}")
                elif order.type_of_order == 'sell':
                    current_holdings = self.holding_dict.get(ticker, 0)
                    if current_holdings >= amount:  # Changed condition to be more explicit
                        sale_proceeds = market_price * amount  # Calculate proceeds first
                        self.holding_dict[ticker] = current_holdings - amount  # Update holdings
                        if self.holding_dict[ticker] <= 0:  # Changed to handle small floating point differences
                            del self.holding_dict[ticker]
                        self.free_cash += sale_proceeds  # Add proceeds to cash
                        order.accepted = 'Y'
                        if vis:
                            print(f"Sold {amount} shares of {ticker} at {market_price} per share for total of {sale_proceeds}")
                            print(f"Updated cash balance: {self.free_cash}")
                    else:
                        if vis:
                            print(f"Not enough shares to sell {ticker}. Have: {current_holdings}, Want to sell: {amount}")
        process_orders_list(orders, market_data)
        return orders

# Data providers live in data_providers.py; re-exported here so
# `from backtesting import YFinanceProvider, BinanceProvider` keeps working.
from data_providers import (  # noqa: E402,F401
    ExchangeDataProvider, YFinanceProvider, FMPProvider, TiingoProvider, BinanceProvider, make_provider,
)

class Market:
    def __init__(self, exchange_providers):
        """
        exchange_providers: dict
            A dictionary mapping exchange names to ExchangeDataProvider instances.
        """
        self.exchange_providers = exchange_providers
        self.market_data = {}
        self.download_all_data()

    def download_all_data(self):
        for exchange, provider in self.exchange_providers.items():
            data = provider.download_data()
            data = provider.calculate_market_cap(data)
            # Carry the last known price over days an asset didn't trade (weekends,
            # holidays, mixing crypto with stocks) so portfolio values stay defined.
            self.market_data[exchange] = data.ffill()

    def get_data_until(self, current_date, exchange=None):
        if exchange:
            # Return filtered data for a specific exchange.
            return self.market_data[exchange].loc[:current_date]
        else:
            # Return filtered data for all exchanges.
            filtered = {}
            for exch, data in self.market_data.items():
                filtered[exch] = data.loc[:current_date]
            return filtered
    def get_data_on(self, current_date, exchange=None):
        if exchange:
            # Return filtered data for a specific exchange.
            return self.market_data[exchange].loc[:current_date].iloc[-1]
        else:
            # Return filtered data for all exchanges.
            filtered = {}
            for exch, data in self.market_data.items():
                filtered[exch] = data.loc[:current_date].iloc[-1]
            return filtered