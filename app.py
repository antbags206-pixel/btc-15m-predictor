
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
        raise ValueError("Not enough price history.")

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


def get_direction(start, end):
    if end > start:
        return "UP"
    elif end < start:
        return "DOWN"
    return "FLAT"


@st.fragment(run_every="15s")
def main():

    st.title("₿ Bitcoin 15-Minute Predictor")

    st.caption(
        "Live research dashboard | Experimental model | No automated trading"
    )

    try:
        price, candles = get_market_data()

        forecast, closes = build_forecast(
            price,
            candles
        )

        now = datetime.now(timezone.utc)
        now_timestamp = now.timestamp()

        # Initialize prediction tracking
        if "prediction_history" not in st.session_state:
            st.session_state.prediction_history = []

        if "pending_prediction" not in st.session_state:
            st.session_state.pending_prediction = None

        # Check whether the previous prediction has reached its target
        pending = st.session_state.pending_prediction

        if pending is not None:
            if now_timestamp >= pending["target_timestamp"]:

                actual_price = price

                model_error = abs(
                    pending["predicted_price"] - actual_price
                )

                baseline_error = abs(
                    pending["starting_price"] - actual_price
                )

                predicted_direction = get_direction(
                    pending["starting_price"],
                    pending["predicted_price"]
                )

                actual_direction = get_direction(
                    pending["starting_price"],
                    actual_price
                )

                result = {
                    "Created UTC": pending["created_time"],
                    "Target UTC": pending["target_time"],
                    "Starting Price": pending["starting_price"],
                    "Predicted Price": pending["predicted_price"],
                    "Actual Price": actual_price,
                    "Model Error": round(model_error, 2),
                    "Baseline Error": round(baseline_error, 2),
                    "Predicted Direction": predicted_direction,
                    "Actual Direction": actual_direction,
                    "Direction Correct": (
                        predicted_direction == actual_direction
                    )
                }

                st.session_state.prediction_history.append(result)

                st.session_state.pending_prediction = None

        # Start a new 15-minute prediction if none is pending
        if st.session_state.pending_prediction is None:

            target_timestamp = now_timestamp + 900

            st.session_state.pending_prediction = {
                "created_time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "target_time": datetime.fromtimestamp(
                    target_timestamp,
                    timezone.utc
                ).strftime("%Y-%m-%d %H:%M:%S"),
                "target_timestamp": target_timestamp,
                "starting_price": price,
                "predicted_price": forecast[-1]["Predicted Price"]
            }

        pending = st.session_state.pending_prediction

        final_target = forecast[-1]["Predicted Price"]

        # Live market information
        st.caption(
            "Last updated: "
            + now.strftime("%Y-%m-%d %H:%M:%S UTC")
        )

        st.subheader("Live Bitcoin Market")

        col1, col2, col3 = st.columns(3)

        col1.metric(
            "BTC Spot Price",
            f"${price:,.2f}"
        )

        col2.metric(
            "Live 15-Minute Forecast",
            f"${final_target:,.2f}",
            f"{final_target - price:+,.2f}"
        )

        col3.metric(
            "Tracked Prediction Target",
            f"${pending['predicted_price']:,.2f}"
        )

        st.caption(
            "The tracked target is saved and will not change "
            "during its 15-minute measurement period."
        )

        st.divider()

        # Market indicators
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

        st.subheader("Market Indicators")

        col1, col2, col3, col4 = st.columns(4)

        col1.metric("1-Minute Change", f"{momentum_1m:+.3f}%")
        col2.metric("5-Minute Change", f"{momentum_5m:+.3f}%")
        col3.metric("15-Minute Change", f"{momentum_15m:+.3f}%")
        col4.metric("Volatility", f"{volatility:.4f}%")

        st.caption(
            f"Recent 15-minute high: ${high_15m:,.2f} | "
            f"Low: ${low_15m:,.2f}"
        )

        st.divider()

        # Price movement chart
        st.subheader("BTC Price Movement")

        chart_prices = (
            closes[-30:]
            + [price]
            + [
                point["Predicted Price"]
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
            height=300
        )

        st.caption(
            "Zero is the current price. Positive means higher; "
            "negative means lower. The final 15 points are forecasts."
        )

        st.divider()

        # Forecast table
        st.subheader("Minute-by-Minute Forecast")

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

        # Prediction tracking
        st.subheader("15-Minute Prediction Tracking")

        target_time = datetime.fromtimestamp(
            pending["target_timestamp"],
            timezone.utc
        )

        remaining = max(
            0,
            int(pending["target_timestamp"] - now_timestamp)
        )

        minutes_left = remaining // 60
        seconds_left = remaining % 60

        col1, col2 = st.columns(2)

        col1.metric(
            "Time Until Measurement",
            f"{minutes_left}m {seconds_left}s"
        )

        col2.metric(
            "Prediction Starting Price",
            f"${pending['starting_price']:,.2f}"
        )

        st.write(
            f"**Target time:** {target_time.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )

        st.write(
            f"**Saved predicted price:** ${pending['predicted_price']:,.2f}"
        )

        st.info(
            "This prediction is locked. When the 15-minute period "
            "ends, the app will record the observed BTC price and "
            "calculate the prediction error."
        )

        st.divider()

        # Completed prediction results
        st.subheader("Model Performance")

        history = st.session_state.prediction_history

        if len(history) > 0:

            history_df = pd.DataFrame(history)

            model_mae = history_df["Model Error"].mean()
            baseline_mae = history_df["Baseline Error"].mean()

            direction_accuracy = (
                history_df["Direction Correct"].mean() * 100
            )

            col1, col2, col3 = st.columns(3)

            col1.metric(
                "Completed Predictions",
                len(history)
            )

            col2.metric(
                "Model Average Error",
                f"${model_mae:,.2f}"
            )

            col3.metric(
                "Baseline Average Error",
                f"${baseline_mae:,.2f}"
            )

            st.metric(
                "Direction Accuracy",
                f"{direction_accuracy:.1f}%"
            )

            st.dataframe(
                history_df,
                hide_index=True,
                use_container_width=True
            )

            csv_data = history_df.to_csv(index=False)

            st.download_button(
                "Download Prediction History CSV",
                data=csv_data,
                file_name="btc_prediction_history.csv",
                mime="text/csv"
            )

            if model_mae < baseline_mae:
                st.success(
                    "So far, the model has lower average error "
                    "than the persistence baseline."
                )
            elif model_mae > baseline_mae:
                st.warning(
                    "So far, the persistence baseline has lower "
                    "average error than the model."
                )
            else:
                st.info(
                    "The model and baseline currently have equal "
                    "average error."
                )

        else:
            st.info(
                "No completed predictions yet. The first result "
                "will appear after the initial 15-minute period."
            )

        st.divider()

        st.caption(
            "Research only. Predictions are experimental and "
            "have not been proven profitable or accurate. "
            "Tracking uses the active browser session and may "
            "reset if the session restarts."
        )

    except Exception as error:
        st.error(f"Market data error: {error}")


main()
