
import streamlit as st
import requests
import pandas as pd
import math
from datetime import datetime, timezone

st.set_page_config(
    page_title="BTC 15-Minute Predictor",
    page_icon="₿",
    layout="wide"
)

st.title("₿ Bitcoin 15-Minute Predictor")
st.caption("Experimental research dashboard — no automated trading.")

COINBASE_SPOT = "https://api.coinbase.com/v2/prices/BTC-USD/spot"
COINBASE_CANDLES = (
    "https://api.exchange.coinbase.com/products/"
    "BTC-USD/candles"
)


@st.cache_data(ttl=10)
def get_market_data():
    headers = {
        "User-Agent": "BTC-15m-Research-Dashboard"
    }

    spot_response = requests.get(
        COINBASE_SPOT,
        headers=headers,
        timeout=15
    )
    spot_response.raise_for_status()

    price = float(
        spot_response.json()["data"]["amount"]
    )

    candle_response = requests.get(
        COINBASE_CANDLES,
        params={
            "granularity": 60,
            "limit": 100
        },
        headers=headers,
        timeout=15
    )
    candle_response.raise_for_status()

    candles = candle_response.json()

    if not isinstance(candles, list) or len(candles) < 20:
        raise ValueError("Not enough candle data received.")

    candles = sorted(candles, key=lambda candle: candle[0])

    return price, candles


def build_forecast(price, candles):
    closes = [
        float(candle[4])
        for candle in candles
    ]

    if len(closes) < 16:
        raise ValueError("Not enough price history for forecast.")

    momentum_5m = math.log(
        closes[-1] / closes[-6]
    ) / 5

    decay = 0.90
    forecast = []
    projected_price = price

    for minute in range(1, 16):
        projected_price *= math.exp(
            momentum_5m * (decay ** minute)
        )

        forecast.append({
            "Minute": minute,
            "Predicted Price": round(projected_price, 2)
        })

    return forecast, closes


def main():
    try:
        price, candles = get_market_data()

        forecast, closes = build_forecast(
            price,
            candles
        )

        momentum_1m = (
            (closes[-1] / closes[-2]) - 1
        ) * 100

        momentum_5m = (
            (closes[-1] / closes[-6]) - 1
        ) * 100

        momentum_15m = (
            (closes[-1] / closes[-16]) - 1
        ) * 100

        recent_changes = [
            (closes[i] / closes[i - 1]) - 1
            for i in range(1, len(closes))
        ]

        volatility = (
            pd.Series(recent_changes).std() * 100
        )

        high_15m = max(closes[-15:])
        low_15m = min(closes[-15:])

        final_target = forecast[-1]["Predicted Price"]

        st.caption(
            "Last updated: "
            + datetime.now(timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%S UTC"
            )
        )

        st.subheader("Live Bitcoin Market")

        col1, col2, col3 = st.columns(3)

        col1.metric(
            "BTC Spot Price",
            f"${price:,.2f}"
        )

        col2.metric(
            "15-Minute Forecast",
            f"${final_target:,.2f}",
            f"{final_target - price:+,.2f}"
        )

        col3.metric(
            "15-Minute Range",
            f"${low_15m:,.2f} – ${high_15m:,.2f}"
        )

        st.divider()

        st.subheader("Market Indicators")

        col1, col2, col3, col4 = st.columns(4)

        col1.metric(
            "1-Minute Change",
            f"{momentum_1m:+.3f}%"
        )

        col2.metric(
            "5-Minute Change",
            f"{momentum_5m:+.3f}%"
        )

        col3.metric(
            "15-Minute Change",
            f"{momentum_15m:+.3f}%"
        )

        col4.metric(
            "1-Minute Volatility",
            f"{volatility:.4f}%"
        )

        st.divider()

        st.subheader("BTC Price Movement")

        history_prices = closes[-30:]

        chart_prices = (
            history_prices
            + [float(price)]
            + [
                float(point["Predicted Price"])
                for point in forecast
            ]
        )

        chart_changes = [
            round(value - price, 2)
            for value in chart_prices
        ]

        chart_df = pd.DataFrame({
            "Dollars from Current Price": chart_changes
        })

        st.line_chart(
            chart_df,
            height=350
        )

        st.caption(
            "Zero represents the current BTC spot price. "
            "Positive values mean BTC is above current price; "
            "negative values mean it is below. "
            "The final 15 points are projected prices."
        )

        st.divider()

        st.subheader("15-Minute Forecast Table")

        forecast_df = pd.DataFrame(forecast)

        forecast_df["Predicted Price"] = (
            forecast_df["Predicted Price"].map(
                lambda value: f"${value:,.2f}"
            )
        )

        st.dataframe(
            forecast_df,
            hide_index=True,
            use_container_width=True
        )

        st.divider()

        direction = (
            "UP"
            if final_target > price
            else "DOWN"
            if final_target < price
            else "FLAT"
        )

        st.subheader("Projected Settlement Direction")

        st.metric(
            "Experimental Direction",
            direction
        )

        st.warning(
            "This is an experimental damped-momentum baseline, "
            "not a validated AI prediction. Forecast accuracy "
            "has not yet been established. No calibrated "
            "directional probabilities are provided."
        )

    except Exception as error:
        st.error(f"Market data error: {error}")


main()
