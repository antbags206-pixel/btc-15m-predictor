app.py

import streamlit as st
import requests
from datetime import datetime, timezone

st.set_page_config(
    page_title="BTC 15M Predictor",
    page_icon="₿",
    layout="wide"
)

st.title("₿ BTC 15-Minute Predictor")
st.caption("Research dashboard | Experimental")

@st.cache_data(ttl=15)
def get_btc_price():
    url = "https://api.coinbase.com/v2/prices/BTC-USD/spot"
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    return float(response.json()["data"]["amount"])

try:
    price = get_btc_price()
    st.metric("Bitcoin Spot Price", f"${price:,.2f}")
    st.caption(
        "Coinbase spot price | Updated: "
        + datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    )
except Exception as e:
    st.error(f"Price feed unavailable: {e}")

st.divider()

st.subheader("15-Minute Forecast")

st.info(
    "Prediction engine is being developed. "
    "No unverified predictions are displayed."
)

col1, col2 = st.columns(2)

with col1:
    st.metric("Predicted Settlement", "Awaiting model")

with col2:
    st.metric("Directional Probability", "Awaiting model")

st.divider()

st.subheader("Model Performance")

st.write("Historical prediction tracking will appear here.")

st.caption(
    "Research only. No automated trading. "
    "Predictions must be validated before use."
)
