"""Strategy and Order: the single definition used by backtesting, model_runner and paper trading."""


class Strategy:
    def __init__(self, providers , strategy_function,get_market_data=None, get_portfolio_data=None,frequency="1d"):
        self.frequency = frequency
        self.strategy_function = strategy_function
        self.get_market_data = get_market_data
        self.get_portfolio_data = get_portfolio_data
        self.providers  = providers 

    def strategy(self):
        orders = []

        return orders

    def get_orders(self,current_date):
        orders = self.strategy_function(
            current_date,
            get_market_data = self.get_market_data ,
            get_portfolio_data = self.get_portfolio_data
            )
        current_market_data = self.get_market_data(current_date)
        #for order in orders:
        #    # Fetch the closing price for the order's ticker for the current date
        #    # This assumes market data has a structure where you can access the closing price for a specific date and ticker
        #    # Adjust the access method based on your actual data structure
        #    current_market_data = self.get_market_data(current_date)
        #    for exchange in current_market_data:
        #        closing_price = exchange[order.ticker]['Close']#.loc[-1]
        #        order.price = closing_price
        if isinstance(current_market_data, dict):
            for order in orders:
                for exchange_name, df in current_market_data.items():
                    try:
                        # Assuming the DataFrame is indexed by dates and has columns for each ticker,
                        # and that the ticker data is itself a DataFrame with a 'Close' column.
                        closing_price = df.loc[current_date, order.ticker]['Close']
                    except KeyError:
                        # If data for the specific ticker or date is missing, continue to the next exchange
                        continue
                    # Optionally, decide if you want to use data from the first matching exchange,
                    # or combine data from multiple exchanges in some way.
                    order.price = closing_price
                    break  # Exit the inner loop after setting the price once
        else:
            # If it's not a dict, assume it's a single DataFrame.
            for order in orders:
                order.price = current_market_data.loc[current_date, order.ticker]['Close']
        return orders

class Order:
    def __init__(self,market, ticker,type_of_order,amount,date, price=0):
        self.market = market
        self.ticker = ticker
        self.type_of_order = type_of_order
        self.amount = amount
        self.price = price
        self.date = date
        self.accepted = ''
