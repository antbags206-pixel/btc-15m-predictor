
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

HISTORY_URL = (
    "https://raw.githubusercontent.com/"
    "antbags206-pixel/btc-15m-predictor/"
    "main/predictions.csv"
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


@st.cache_data(ttl=30)
def get_prediction_history():
    response = requests.get(
        HISTORY_URL,
        headers={"User-Agent": "BTC-15m-Research-Dashboard"},
        timeout=15
    )
    response.raise_for_status()

    from io import StringIO

    return pd.read_csv(StringIO(response.text))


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

        final_target = forecast[-1]["Predicted Price"]

        st.caption(
            "Last updated: "
            + now.strftime("%Y-%m-%d %H:%M:%S UTC")
        )

        # LIVE MARKET

        st.subheader("Live Bitcoin Market")

        col1, col2 = st.columns(2)

        col1.metric(
            "BTC Spot Price",
            f"${price:,.2f}"
        )

        col2.metric(
            "Live 15-Minute Forecast",
            f"${final_target:,.2f}",
            f"{final_target - price:+,.2f}"
        )

        st.divider()

        # MARKET INDICATORS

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
            "Volatility",
            f"{volatility:.4f}%"
        )

        st.caption(
            f"Recent 15-minute high: ${high_15m:,.2f} | "
            f"Low: ${low_15m:,.2f}"
        )

        st.divider()

        # PRICE CHART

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

        # FORECAST TABLE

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

        # GITHUB PREDICTION HISTORY

        st.subheader("15-Minute Prediction Tracking")

        try:
            history_df = get_prediction_history()

            if history_df.empty:
                st.info("No predictions have been recorded yet.")

            else:
                pending_rows = history_df[
                    history_df["status"] == "pending"
                ]

                completed = history_df[
                    history_df["status"] == "completed"
                ].copy()

                if not pending_rows.empty:

                    pending = pending_rows.iloc[-1]

                    target_time = pd.to_datetime(
                        pending["target_utc"],
                        utc=True
                    )

                    remaining = max(
                        0,
                        int(
                            (
                                target_time -
                                pd.Timestamp.now(tz="UTC")
                            ).total_seconds()
                        )
                    )

                    minutes_left = remaining // 60
                    seconds_left = remaining % 60

                    col1, col2, col3 = st.columns(3)

                    col1.metric(
                        "Time Until Measurement",
                        f"{minutes_left}m {seconds_left}s"
                    )

                    col2.metric(
                        "Starting Price",
                        f"${float(pending['starting_price']):,.2f}"
                    )

                    col3.metric(
                        "Locked Prediction",
                        f"${float(pending['predicted_price']):,.2f}"
                    )

                    st.caption(
                        "Target time: "
                        + target_time.strftime(
                            "%Y-%m-%d %H:%M:%S UTC"
                        )
                    )

                    st.info(
                        "This prediction is stored by GitHub Actions. "
                        "The result will be measured using Coinbase's "
                        "historical one-minute candle."
                    )

                else:
                    st.info(
                        "No prediction is currently pending."
                    )

                st.divider()

                # PERFORMANCE

                st.subheader("Model Performance")

                if not completed.empty:

                    completed["model_error"] = pd.to_numeric(
                        completed["model_error"],
                        errors="coerce"
                    )

                    completed["baseline_error"] = pd.to_numeric(
                        completed["baseline_error"],
                        errors="coerce"
                    )

                    completed["direction_correct"] = (
                        completed["direction_correct"]
                        .astype(str)
                        .str.lower()
                        .map({
                            "true": True,
                            "false": False
                        })
                    )

                    valid = completed.dropna(
                        subset=[
                            "model_error",
                            "baseline_error"
                        ]
                    )

                    if not valid.empty:

                        model_mae = valid["model_error"].mean()

                        baseline_mae = valid[
                            "baseline_error"
                        ].mean()

                        direction_accuracy = (
                            valid["direction_correct"].mean() * 100
                        )

                        col1, col2, col3 = st.columns(3)

                        col1.metric(
                            "Completed Predictions",
                            len(valid)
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

                        difference = model_mae - baseline_mae

                        st.metric(
                            "Model vs. Baseline",
                            f"${abs(difference):,.2f}",
                            (
                                "Better than baseline"
                                if difference < 0
                                else "Worse than baseline"
                                if difference > 0
                                else "Equal to baseline"
                            ),
                            delta_color=(
                                "normal"
                                if difference < 0
                                else "inverse"
                            )
                        )

                        if model_mae < baseline_mae:
                            st.success(
                                "The model currently has lower average "
                                "error than the no-movement baseline."
                            )

                        elif model_mae > baseline_mae:
                            st.warning(
                                "The no-movement baseline currently "
                                "has lower average error."
                            )

                        else:
                            st.info(
                                "The model and baseline currently "
                                "have equal average error."
                            )

                        st.caption(
                            "Results are historical measurements, "
                            "not proof of future predictive accuracy."
                        )

                    else:
                        st.info(
                            "Completed records are waiting for valid "
                            "error measurements."
                        )

                else:
                    st.info(
                        "No completed predictions yet. "
                        "Results will appear after the first "
                        "15-minute measurement."
                    )

                st.divider()

                # HISTORY TABLE

                st.subheader("Prediction History")

                display_columns = [
                    "created_utc",
                    "starting_price",
                    "predicted_price",
                    "actual_price",
                    "model_error",
                    "baseline_error",
                    "predicted_direction",
                    "actual_direction",
                    "status"
                ]

                available_columns = [
                    column for column in display_columns
                    if column in history_df.columns
                ]

                st.dataframe(
                    history_df[available_columns].sort_values(
                        "created_utc",
                        ascending=False
                    ),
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

        except Exception as history_error:
            st.warning(
                "Could not load GitHub prediction history: "
                + str(history_error)
            )

        st.divider()

        st.caption(
            "Research only. Predictions are experimental and "
            "have not been proven profitable or accurate. "
            "Historical performance comes from GitHub Actions "
            "and is independent of the browser session."
        )

    except Exception as error:
        st.error(f"Market data error: {error}")


main()
