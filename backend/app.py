from flask import Flask, jsonify, send_from_directory, make_response
from flask_cors import CORS
from dotenv import load_dotenv
import os
import sys
from datetime import datetime, timedelta

# Load environment variables
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))

# Initialize Flask app
app = Flask(__name__, static_folder='static')

# Configure CORS to allow all origins for all routes
CORS(app)

# Make src/ importable (backtester, strategy templates, config)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from config import get_supabase_client  # noqa: E402
from builder import builder  # noqa: E402

app.register_blueprint(builder)


class _LazySupabase:
    """Creates the Supabase client on first use, so the strategy builder works without Supabase set up."""

    def __getattr__(self, name):
        return getattr(get_supabase_client(), name)


supabase = _LazySupabase()

@app.route('/')
def serve_test_page():
    response = make_response(send_from_directory('static', 'test.html'))
    # Add CORS headers
    response.headers.add('Access-Control-Allow-Origin', '*')
    response.headers.add('Access-Control-Allow-Methods', 'GET')
    response.headers.add('Access-Control-Allow-Headers', 'Content-Type')
    return response

@app.route('/api/models', methods=['GET'])
def get_models():
    """Get all trading models"""
    try:
        response = supabase.table('d_models').select("*").execute()
        return jsonify(response.data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/models/<int:model_hash>/performance', methods=['GET'])
def get_model_performance(model_hash):
    """Get performance metrics for a specific model"""
    try:
        # Get portfolio values for the model
        portfolio_values = supabase.table('f_portfolio_value')\
            .select("*")\
            .eq('model_hash', model_hash)\
            .order('portfolio_date', desc=True)\
            .execute()

        # Calculate daily returns and other metrics
        values_by_date = {}
        for value in portfolio_values.data:
            date = value['portfolio_date']
            if date not in values_by_date:
                values_by_date[date] = 0
            values_by_date[date] += value['total_price']

        # Convert to list and sort by date
        daily_values = [
            {"date": date, "value": value} 
            for date, value in values_by_date.items()
        ]
        daily_values.sort(key=lambda x: x['date'])
        #print(daily_values)
        return jsonify({
            "daily_values": daily_values,
            "total_records": len(daily_values)
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/models/<int:model_hash>/transactions', methods=['GET'])
def get_model_transactions(model_hash):
    """Get recent transactions for a specific model"""
    try:
        transactions = supabase.table('f_portfolio_transaction')\
            .select("*")\
            .eq('model_hash', model_hash)\
            .order('transaction_date', desc=True)\
            .execute()

        return jsonify(transactions.data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/models/<int:model_hash>/current_holdings', methods=['GET'])
def get_current_holdings(model_hash):
    """Get current portfolio holdings for a specific model"""
    try:
        latest_holdings = supabase.table('f_portfolio_value')\
            .select("*")\
            .eq('model_hash', model_hash)\
            .order('portfolio_date', desc=True)\
            .execute()

        # Group by ticker to get latest holding for each
        holdings = {}
        for holding in latest_holdings.data:
            ticker = holding['ticker']
            if ticker not in holdings:
                holdings[ticker] = {
                    'amount': holding['amount'],
                    'current_value': holding['total_price'],
                    'last_updated': holding['portfolio_date']
                }

        return jsonify(list(holdings.items()))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/summary', methods=['GET'])
def get_summary():
    """Get summary statistics for all models"""
    try:
        # Get total number of models
        models = supabase.table('d_models').select("count").execute()
        
        # Get recent transactions
        recent_transactions = supabase.table('f_portfolio_transaction')\
            .select("*")\
            .order('transaction_date', desc=True)\
            .limit(5)\
            .execute()

        # Get latest portfolio values
        latest_values = supabase.table('f_portfolio_value')\
            .select("*")\
            .order('portfolio_date', desc=True)\
            .limit(5)\
            .execute()

        return jsonify({
            "total_models": len(models.data),
            "recent_transactions": recent_transactions.data,
            "latest_portfolio_values": latest_values.data
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    # Enable debug mode and specify host and port
    app.run(debug=True, host='0.0.0.0', port=8000)
