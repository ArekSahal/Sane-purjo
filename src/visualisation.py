import streamlit as st
import psycopg2
import pandas as pd
import altair as alt
from config import get_postgres_dsn

# Fetch unique tickers from the database
def fetch_model_names():
    conn = psycopg2.connect(get_postgres_dsn())
    cur = conn.cursor()
    cur.execute("SELECT model_name FROM d_models;")
    model_names = cur.fetchall()
    conn.close()
    return [name[0] for name in model_names]
# Updated fetch_data function to accept a list of tickers
def fetch_data(selected_model_name):
    conn = psycopg2.connect(get_postgres_dsn())
    cur = conn.cursor()
    query = """
    SELECT fpv.portfolio_date, fpv.amount, fpv.snapshot_price, fpv.total_price, fpv.ticker, fpv.backtesting
    FROM f_portfolio_value fpv
    JOIN d_models dm ON fpv.model_hash = dm.hash
    WHERE dm.model_name = %s
    ORDER BY fpv.portfolio_date;
    """
    cur.execute(query, (selected_model_name,))
    rows = cur.fetchall()
    conn.close()
    # Assuming you have column names setup correctly in your fetch
    df= pd.DataFrame(rows, columns=["portfolio_date", "amount", "snapshot_price", "total_price", "ticker", "backtesting"])
    df['portfolio_date'] = pd.to_datetime(df['portfolio_date'])
    df['total_price'] = df['total_price'].astype(float)

    return df

def fetch_unique_tickers():
    # Assuming you replace "##my connection details" with your actual database connection string
    conn = psycopg2.connect(get_postgres_dsn())
    cur = conn.cursor()
    # SQL query to select distinct tickers from the fact table
    cur.execute("SELECT DISTINCT ticker FROM f_portfolio_value ORDER BY ticker;")
    tickers = cur.fetchall()
    conn.close()
    # Extract tickers from the fetched rows and return them as a list
    return [ticker[0] for ticker in tickers]

# Assume fetch_model_names and fetch_data are defined as above

def main():
    st.title("Portfolio Values by Model")

    model_names = fetch_model_names()
    tickers = fetch_unique_tickers()

    selected_model_name = st.selectbox("Select a Model Name:", model_names)
    # This multiselect is now used only for visualization purposes, not for data fetching
    selected_tickers_for_visualization = st.multiselect("Select Tickers for Visualization:", tickers, default=tickers[:5])

    if selected_model_name:
        data = fetch_data(selected_model_name)
        st.write(f"Displaying data for model: {selected_model_name}")

        # Filter the DataFrame based on selected tickers for visualization
        if selected_tickers_for_visualization:
            filtered_data = data[data['ticker'].isin(selected_tickers_for_visualization)]
        else:
            filtered_data = data

        st.dataframe(filtered_data)

        # Proceed to plot if filtered_data is not empty
        if not filtered_data.empty:
            chart = alt.Chart(filtered_data).mark_line().encode(
                x='portfolio_date:T',
                y='total_price:Q',
                color='ticker:N',  # Color lines by ticker
                tooltip=['portfolio_date', 'total_price', 'ticker']
            ).interactive().properties(
                width=800,
                height=400
            )
            st.altair_chart(chart, use_container_width=True)

if __name__ == "__main__":
    main()

