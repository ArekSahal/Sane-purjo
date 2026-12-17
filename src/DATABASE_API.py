from supabase import create_client
import hashlib
import pandas as pd
# Ensure tables are set up in SUPABASE frontend. I could not create them using the api.
def upsert_model(supabase_client, model_name, score, function_code, date_added, date_updated):
    # Create a consistent hash of the model name using SHA-256
    # Note: The hash is reduced in size to fit into an INT column.
    model_hash = int(hashlib.sha256(model_name.encode('utf-8')).hexdigest(), 16) % (10 ** 10)
    #create_model(supabase_client)
    # SQL command to upsert data
    # The ON CONFLICT clause specifies the action to take if a conflict is encountered.
    # In this case, it updates the score, function_code, and date_updated columns for rows with a matching hash.
    
    # Execute SQL command
    data = {
    "model_name": model_name,
    "score": score,
    "function_code": function_code,
    "date_added": date_added.isoformat(),
    "date_updated": date_updated.isoformat(),
    "model_hash": model_hash
    }
    print(data)
    response = supabase_client.table("d_models").upsert(data, on_conflict=["model_name"]).execute()


from datetime import datetime


def upsert_portfolio_value(supabase_client, model_name, portfolio_date, ticker, amount, snapshot_price, backtesting):
    """Upserts a portfolio value entry into Supabase."""
    
    # Handle NaN values
    if pd.isna(amount) or pd.isna(snapshot_price):
        return  # Skip this record if amount or price is NaN
    
    # Calculate total price
    total_price = float(amount) * float(snapshot_price)  # Convert to float to ensure JSON compatibility
    
    # Generate model hash
    model_hash = int(hashlib.sha256(model_name.encode('utf-8')).hexdigest(), 16) % (10 ** 10)
    concat_str = f"{model_hash}{portfolio_date.isoformat()}{ticker}{backtesting}"
    trx_hash = int(hashlib.sha256(concat_str.encode('utf-8')).hexdigest(), 16) % (10 ** 10)
    
    # Ensure all numeric values are converted to standard Python floats
    data = {
        "model_hash": int(model_hash),
        "trx_hash": int(trx_hash),
        "portfolio_date": portfolio_date.isoformat(),
        "ticker": str(ticker),
        "amount": float(amount),
        "snapshot_price": float(snapshot_price),
        "total_price": float(total_price),
        "backtesting": backtesting == 'Backtesting'
    }

    try:
        response = supabase_client.table("f_portfolio_value").upsert(data, on_conflict=["trx_hash"]).execute()
    except Exception as e:
        print(f"Error upserting portfolio value for {ticker}: {e}")
        print(f"Data: {data}")

def upsert_portfolio_transaction(supabase_client, model_name, transaction_date, transaction_type, ticker, amount, price_per_unit,backtesting):
    #create_portfolio_transaction(supabase_client)
    model_hash = int(hashlib.sha256(model_name.encode('utf-8')).hexdigest(), 16) % (10 ** 10)
    total_price = amount*price_per_unit
    # SQL command for the upsert operation
    concat_str = f"{model_hash}{transaction_date.isoformat()}{transaction_type}{ticker}{backtesting}"

    trx_hash = int(hashlib.sha256(concat_str.encode('utf-8')).hexdigest(), 16) % (10 ** 10)

    data = {
        "model_hash": model_hash,
        "trx_hash": trx_hash,
        "transaction_date": transaction_date.isoformat(),
        "transaction_type": transaction_type,
        "ticker": ticker,
        "amount": amount,
        "snapshot_price": price_per_unit,
        "total_price": total_price,
        "backtesting": backtesting == 'Backtesting'
    }
    #print(data)
    # Execute the upsert command
    response = supabase_client.table("f_portfolio_transaction").upsert(data, on_conflict=["trx_hash"]).execute()