
import streamlit as st
import requests
import pandas as pd
import math

from datetime import datetime, timezone, timedelta

st.set_page_config(
    page_title="BTC 15M Predictor",
    page_icon="₿",
    layout="wide"
)

st.title("₿ BTC 15-Minute Predictor")
st.caption("Live market intelligence | Experimental forecasting")

@st.cache_data(ttl=10)
def get_market_data():
    headers = {"User-Agent": "BTC-15M-Research/1.0"}

    price_response = requests.get(
        "https://api.coinbase.com/v2/prices/BTC-USD/spot",
        headers=headers,
        timeout=10
    )
    price_response.raise_for_status()

    price = float(
        price_response.json()["data"]["amount"]
    )

    candle_response = requests.get(
        "https://api.exchange.coinbase.com/products/BTC-USD/candles",
        params={"granularity": 60},
        headers=headers,
        timeout=10
    )
    candle_response.raise_for_status()

    candles = sorted(
        candle_response.json(),
        key=lambda x: x[0]
    )

    if len(candles) < 20:
        raise ValueError("Insufficient candle history.")

    return price, candles


def percent_change(new, old):
    if old == 0:
        return 0.0
    return (new / old - 1) * 100


def build_forecast(price, candles):
    closes = [float(c[4]) for c in candles]

    # Five-minute momentum baseline
    momentum = math.log(
        closes[-1] / closes[-6]
    ) / 5

    # Dampen momentum as forecast horizon increases
    decay = 0.90

    forecast = []

    for minute in range(1, 16):
        cumulative_return = (
            momentum *
            (1 - decay ** minute) /
            (1 - decay)
        )

        predicted_price = price * math.exp(
            cumulative_return
        )

        forecast.append({
            "Minute": minute,
            "Predicted Price": predicted_price
        })

    return forecast


@st.fragment(run_every="15s")
def live_dashboard():

    try:
        price, candles = get_market_data()

        closes = [float(c[4]) for c in candles]

        change_1m = percent_change(
            closes[-1], closes[-2]
        )

        change_5m = percent_change(
            closes[-1], closes[-6]
        )

        change_15m = percent_change(
            closes[-1], closes[-16]
        )

        recent = candles[-15:]

        volume_15m = sum(
            float(c[5]) for c in recent
        )

        high_15m = max(
            float(c[2]) for c in recent
        )

        low_15m = min(
            float(c[1]) for c in recent
        )

        returns = [
            abs(percent_change(closes[i], closes[i-1]))
            for i in range(len(closes)-15, len(closes))
        ]

        volatility = sum(returns) / len(returns)

        st.subheader("Live Bitcoin Price")

        st.metric(
            "BTC / USD",
            f"${price:,.2f}"
        )

        st.caption(
            "Coinbase | " +
            datetime.now(timezone.utc).strftime(
                "%H:%M:%S UTC"
            )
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
        c2.metric("Avg. Volatility", f"{volatility:.4f}%")

        c1, c2 = st.columns(2)

        c1.metric("15-Min High", f"${high_15m:,.2f}")
        c2.metric("15-Min Low", f"${low_15m:,.2f}")

        st.divider()

        st.subheader("15-Minute Forecast")

        forecast = build_forecast(price, candles)

        target = forecast[-1]["Predicted Price"]

        target_change = percent_change(
            target, price
        )

        c1, c2 = st.columns(2)

        c1.metric(
            "Predicted Settlement",
            f"${target:,.2f}",
            f"{target_change:+.3f}%"
        )

        c2.metric(
            "Projected Dollar Change",
            f"${target-price:+,.2f}"
        )

        st.caption(
            "Experimental damped-momentum baseline. "
            "Not a validated prediction."
        )

        st.subheader("Minute-by-Minute Price Projection")

        now = datetime.now(timezone.utc).replace(
            second=0, microsecond=0
        )

        chart_data = []

        # Show the last 30 available historical candles
        for candle in candles[-30:]:
            timestamp = datetime.fromtimestamp(
                candle[0], timezone.utc
            )

            chart_data.append({
                "Time": timestamp,
                "Actual BTC": float(candle[4]),
                "Forecast": None
            })

        # Show projected prices for the next 15 minutes
        chart_data.append({
            "Time": now,
            "Actual BTC": price,
            "Forecast": price
        })

        for point in forecast:
            chart_data.append({
                "Time": now + timedelta(
                    minutes=point["Minute"]
                ),
                "Actual BTC": None,
                "Forecast": point["Predicted Price"]
            })

        chart_df = pd.DataFrame(chart_data)
        chart_df = chart_df.set_index("Time")

        st.line_chart(
            chart_df,
            height=350
        )

        st.subheader("15-Minute Price Targets")

        forecast_table = pd.DataFrame(forecast)

        forecast_table["Predicted Price"] = (
            forecast_table["Predicted Price"].map(
                lambda x: f"${x:,.2f}"
            )
        )

        forecast_table["Minute"] = (
            forecast_table["Minute"].map(
                lambda x: f"+{x} min"
            )
        )

        st.dataframe(
            forecast_table,
            hide_index=True,
            use_container_width=True
        )

        st.divider()

        st.subheader("Model Performance")

        st.info(
            "Prediction accuracy is not yet calibrated. "
            "Historical forecast tracking is our next step."
        )

        st.metric(
            "Directional Probability",
            "Not calibrated"
        )

        st.caption(
            "Research only. No automated trading."
        )

    except Exception as error:
        st.error(f"Market data error: {error}")


live_dashboard()
