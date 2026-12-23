
import streamlit as st
import requests
from datetime import datetime, timezone

st.set_page_config(
    page_title="BTC 15M Predictor",
    page_icon="₿",
    layout="wide"
)

st.title("₿ BTC 15-Minute Predictor")
st.caption("Live market intelligence | Research only")

@st.cache_data(ttl=10)
def get_market_data():
    headers = {"User-Agent": "BTC-15M-Research/1.0"}

    price_response = requests.get(
        "https://api.coinbase.com/v2/prices/BTC-USD/spot",
        headers=headers,
        timeout=10
    )
    price_response.raise_for_status()
    price = float(price_response.json()["data"]["amount"])

    candle_response = requests.get(
        "https://api.exchange.coinbase.com/products/BTC-USD/candles",
        params={"granularity": 60},
        headers=headers,
        timeout=10
    )
    candle_response.raise_for_status()

    candles = sorted(candle_response.json(), key=lambda x: x[0])

    if len(candles) < 20:
        raise ValueError("Not enough market data received.")

    return price, candles


def percent_change(new, old):
    if not old:
        return 0.0
    return (new / old - 1) * 100


@st.fragment(run_every="15s")
def live_dashboard():

    try:
        price, candles = get_market_data()

        closes = [float(c[4]) for c in candles]
        volumes = [float(c[5]) for c in candles]

        change_1m = percent_change(closes[-1], closes[-2])
        change_5m = percent_change(closes[-1], closes[-6])
        change_15m = percent_change(closes[-1], closes[-16])

        recent = candles[-15:]

        volume_15m = sum(float(c[5]) for c in recent)
        high_15m = max(float(c[2]) for c in recent)
        low_15m = min(float(c[1]) for c in recent)

        returns = [
            abs(percent_change(closes[i], closes[i-1]))
            for i in range(max(1, len(closes)-15), len(closes))
        ]

        volatility = sum(returns) / len(returns) if returns else 0

        st.metric(
            "Bitcoin Spot Price",
            f"${price:,.2f}"
        )

        st.caption(
            "Coinbase | Updated "
            + datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
        )

        st.divider()

        st.subheader("Price Momentum")

        c1, c2, c3 = st.columns(3)

        c1.metric("1 Minute", f"{change_1m:+.3f}%")
        c2.metric("5 Minutes", f"{change_5m:+.3f}%")
        c3.metric("15 Minutes", f"{change_15m:+.3f}%")

        st.divider()

        st.subheader("Market Conditions")

        c1, c2 = st.columns(2)

        c1.metric("15-Min Volume", f"{volume_15m:.4f} BTC")
        c2.metric("Avg. 1-Min Volatility", f"{volatility:.4f}%")

        c1, c2 = st.columns(2)

        c1.metric("15-Min High", f"${high_15m:,.2f}")
        c2.metric("15-Min Low", f"${low_15m:,.2f}")

        st.divider()

        st.subheader("Market Trend")

        if change_5m > 0 and change_15m > 0:
            st.success("Bullish momentum: both periods are positive.")
        elif change_5m < 0 and change_15m < 0:
            st.error("Bearish momentum: both periods are negative.")
        else:
            st.warning("Mixed momentum: short-term trend is not aligned.")

        st.caption(
            "Trend indicators are descriptive, not predictions."
        )

        st.divider()

        st.subheader("15-Minute Prediction Engine")

        st.info(
            "Market data is being collected. "
            "Forecast models are not active yet."
        )

        st.metric("Predicted Settlement", "Awaiting model")
        st.metric("Directional Probability", "Awaiting model")

        st.divider()

        st.subheader("Model Performance")
        st.write("Prediction history will appear here.")

        st.caption(
            "Research only. No automated trading. "
            "All predictions will be evaluated against actual results."
        )

    except Exception as error:
        st.error(f"Market data error: {error}")


live_dashboard()
