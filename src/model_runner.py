from config import get_supabase_client
import pandas as pd
from datetime import datetime, timedelta
from backtesting import Strategy, Order, YFinanceProvider, BinanceProvider, Market
from data_providers import FMPProvider, TiingoProvider, make_provider
import ast
import pandas as pd
from binance.client import Client
from user_keys import get_available_users, get_user_config


class ModelRunner:
    def __init__(self, user_id=None):
        self.supabase = get_supabase_client()
        self.user_id = user_id
        self.binance_client = None
        if user_id:
            self.initialize_binance_client(user_id)
        
    def initialize_binance_client(self, user_id):
        """Initialize Binance client with user-specific credentials."""
        user_config = get_user_config(user_id)
        if user_config:
            self.binance_client = Client(
                user_config["binance_api_key"],
                user_config["binance_secret_key"]
            )
            self.user_id = user_id
        else:
            raise ValueError(f"No configuration found for user: {user_id}")

    def get_available_models(self):
        """Fetch all available models from the database."""
        response = self.supabase.table("d_models").select("*").execute()
        return response.data

    def get_binance_portfolio(self):
        """Get current Binance portfolio balances."""
        try:
            data = self.binance_client.get_account()
            portfolio = []
            
            # Filter for assets with non-zero balances
            for balance in data['balances']:
                total_amount = float(balance['free']) + float(balance['locked'])
                if total_amount > 1e-5:  # Filter out dust
                    ticker = balance['asset'] + 'USDT' if balance['asset'] != 'USDT' else 'USDT'
                    portfolio.append({
                        "ticker": ticker,
                        "amount": total_amount
                    })
            
            # Add USDT as cash
            usdt_balance = next(
                (item for item in portfolio if item['ticker'] == 'USDT'),
                {"ticker": "cash", "amount": 0}
            )
            if usdt_balance['ticker'] == 'USDT':
                portfolio.remove(usdt_balance)
                usdt_balance['ticker'] = 'cash'
            portfolio.append(usdt_balance)
            
            return portfolio
            
        except Exception as e:
            print(f"Error fetching Binance portfolio: {str(e)}")
            return []

    def get_latest_portfolio(self, model_hash, use_binance=False, backtesting=None):
        """Get the latest portfolio values for a specific model.

        backtesting: None reads any rows (old behaviour), True only backtest rows,
        False only paper trading rows.
        """
        if use_binance and self.binance_client:
            return self.get_binance_portfolio()
            
        try:
            # Get the most recent date for this model
            date_query = self.supabase.table("f_portfolio_value") \
                .select("portfolio_date") \
                .eq("model_hash", model_hash)
            if backtesting is not None:
                date_query = date_query.eq("backtesting", backtesting)
            date_query = date_query \
                .order("portfolio_date", desc=True) \
                .limit(1) \
                .execute()
            
            #print(f"Date query result: {date_query.data}")  # Debug print
            
            if not date_query.data:
                print(f"No portfolio data found for model_hash: {model_hash}")  # Debug print
                return []

            latest_date = date_query.data[0]['portfolio_date']
            print(f"Latest date found: {latest_date}")  # Debug print

            # Get all portfolio values for that date
            portfolio_query = self.supabase.table("f_portfolio_value") \
                .select("*") \
                .eq("model_hash", model_hash) \
                .eq("portfolio_date", latest_date)
            if backtesting is not None:
                portfolio_query = portfolio_query.eq("backtesting", backtesting)
            portfolio_query = portfolio_query.execute()
            
            print(f"Portfolio query result: {portfolio_query.data}")  # Debug print

            return [
                {"ticker": item["ticker"], "amount": item["amount"]}
                for item in portfolio_query.data
            ]

        except Exception as e:
            print(f"Error fetching portfolio data: {str(e)}")  # Debug print
            return []

    def run_model(self, model_name, model_code, use_binance=False):
        """Execute the model and return the latest orders."""
        try:
            strategy_function = load_strategy_function(model_name, model_code)

            # Set up the market data providers.
            # Sources come from STOCK_DATA_SOURCE / CRYPTO_DATA_SOURCE (see data_providers.py).
            providers = build_providers(lookback_days=90)

            # Create market instance
            market = Market(providers)
            
            # Get the latest portfolio for this model
            response = self.supabase.table("d_models") \
                .select("model_hash") \
                .eq("model_name", model_name) \
                .execute()
            
            if not response.data:
                raise Exception(f"Model {model_name} not found")
            
            model_hash = response.data[0]['model_hash']
            current_portfolio = self.get_latest_portfolio(model_hash, use_binance=use_binance)

            # Create the strategy instance
            strategy = Strategy(
                providers=providers,
                strategy_function=strategy_function,
                get_market_data=market.get_data_until,
                get_portfolio_data=lambda: current_portfolio
            )

            # Get current orders
            current_date = datetime.now()
            orders = strategy.get_orders(current_date)
            
            return orders

        except Exception as e:
            print(f"Error running model: {str(e)}")
            return []


# Default tickers used when running a stored model. Shared with paper trading.
DEFAULT_BINANCE_TICKERS = ["BTCUSDT", "ETHUSDT"]
DEFAULT_YFINANCE_TICKERS = ["MSFT", "GOOGL"]


def load_strategy_function(model_name, model_code):
    """Turn the strategy source stored in d_models.function_code into a callable."""
    namespace = {
        # Standard libraries
        'pd': pd,
        'datetime': datetime,
        'timedelta': timedelta,

        # All backtesting components
        'Strategy': Strategy,
        'Order': Order,
        'YFinanceProvider': YFinanceProvider,
        'BinanceProvider': BinanceProvider,
        'FMPProvider': FMPProvider,
        'TiingoProvider': TiingoProvider,
        'make_provider': make_provider,
        'Market': Market,

        # Add any other imports that your strategy functions might need
    }
    exec(model_code, namespace)
    return namespace[model_name]


def build_providers(lookback_days=90, binance_tickers=None, yfinance_tickers=None, end_date=None):
    """Create the market data providers a stored model runs against."""
    binance_tickers = DEFAULT_BINANCE_TICKERS if binance_tickers is None else binance_tickers
    yfinance_tickers = DEFAULT_YFINANCE_TICKERS if yfinance_tickers is None else yfinance_tickers
    end = end_date or datetime.now()
    # +1 day so today's (possibly partial) candle is included; end dates are exclusive in yfinance.
    end_str = (end + timedelta(days=1)).strftime("%Y-%m-%d")
    start_str = (end - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    # The concrete source comes from STOCK_DATA_SOURCE / CRYPTO_DATA_SOURCE (see data_providers.py).
    # The "binance"/"yfinance" keys are kept because stored strategies index by them.
    providers = {}
    if binance_tickers:
        providers["binance"] = make_provider("crypto", binance_tickers, start_str, end_str)
    if yfinance_tickers:
        providers["yfinance"] = make_provider("stocks", yfinance_tickers, start_str, end_str)
    return providers

def main():
    # First, choose between user mode and backtest mode
    print("\nSelect Mode:")
    print("1. User Mode (Live Binance Portfolio)")
    print("2. Backtest Mode")
    
    while True:
        try:
            mode_selection = int(input("\nSelect mode number (or 0 to exit): "))
            if mode_selection == 0:
                return
            if mode_selection in [1, 2]:
                break
            print("Invalid selection. Please try again.")
        except ValueError:
            print("Please enter a valid number.")

    runner = None
    use_binance = False

    if mode_selection == 1:  # User Mode
        # Get available users
        available_users = get_available_users()
        
        # Display available users
        print("\nAvailable Users:")
        for i, user_id in enumerate(available_users, 1):
            user_config = get_user_config(user_id)
            print(f"{i}. {user_config['name']} ({user_id})")
        
        # Get user selection
        while True:
            try:
                selection = int(input("\nSelect a user number (or 0 to exit): "))
                if selection == 0:
                    return
                if 1 <= selection <= len(available_users):
                    selected_user = available_users[selection - 1]
                    break
                print("Invalid selection. Please try again.")
            except ValueError:
                print("Please enter a valid number.")
        
        # Initialize ModelRunner with selected user and set use_binance to True
        runner = ModelRunner(selected_user)
        use_binance = True
    else:  # Backtest Mode
        # Initialize ModelRunner without user
        runner = ModelRunner()
        use_binance = False
    
    # Get available models
    models = runner.get_available_models()
    
    # Display available models
    print("\nAvailable Models:")
    for i, model in enumerate(models, 1):
        print(f"{i}. {model['model_name']}")
    
    # Get model selection
    while True:
        try:
            selection = int(input("\nSelect a model number to run (or 0 to exit): "))
            if selection == 0:
                return
            if 1 <= selection <= len(models):
                break
            print("Invalid selection. Please try again.")
        except ValueError:
            print("Please enter a valid number.")
    
    selected_model = models[selection - 1]
    model_hash = selected_model['model_hash']
    
    # Get and display current portfolio
    current_portfolio = runner.get_latest_portfolio(model_hash, use_binance=use_binance)
    print(f"\nCurrent Portfolio for {selected_model['model_name']}:")
    if current_portfolio:
        total_value = 0
        for holding in current_portfolio:
            if holding['ticker'] == 'cash':
                print(f"Cash: ${holding['amount']:,.2f}")
            else:
                print(f"{holding['ticker']}: {holding['amount']} units")
    else:
        print("No current portfolio data found.")
    
    # Run the selected model
    print(f"\nRunning model: {selected_model['model_name']}")
    orders = runner.run_model(
        selected_model['model_name'],
        selected_model['function_code'],
        use_binance=use_binance
    )
    
    # Display results
    if orders:
        print("\nGenerated Orders:")
        for order in orders:
            print(f"- {order.type_of_order.upper()} {order.amount} {order.ticker} @ market price")
    else:
        print("\nNo orders generated.")

if __name__ == "__main__":
    main() 