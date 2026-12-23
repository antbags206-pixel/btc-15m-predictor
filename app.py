
import streamlit as st
import requests
import pandas as pd
import math
from datetime import datetime, timezone
from pathlib import Path
from technical_features import calculate_features

st.set_page_config(
    page_title="BTC 15-Minute Predictor",
    page_icon="₿",
    layout="centered"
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


def show_tracker(history, now):
    pending = history[history.status == "pending"]
    if not pending.empty:
        row = pending.iloc[-1]
        target = pd.to_datetime(row.target_utc, utc=True)
        local = target.tz_convert("America/Los_Angeles").strftime("%I:%M:%S %p %Z")
        left = math.ceil((target - now).total_seconds())
        if left > 0:
            status = f"{left // 60}:{left % 60:02d} left"
        else:
            status = "Waiting for result"
        st.write(f"**Locked forecast ${row.predicted_price:,.2f}** · {status}")
        st.caption(f"Started at ${row.starting_price:,.2f} · Target {local}")
        if left < -1800:
            st.warning("Result over 30 minutes late. Check GitHub Actions.")
    else:
        st.caption("No active prediction.")

    done = history[history.status == "completed"].dropna(
        subset=["model_error", "baseline_error", "actual_price"]
    )
    if done.empty:
        st.caption("Waiting for the first completed forecast.")
    else:
        hits = done.direction_correct.astype(str).str.lower().map({"true": 1, "false": 0}).dropna()
        score = f"{int(hits.sum())} of {len(hits)} correct ({hits.mean():.0%})" if len(hits) else "Direction unavailable"
        st.caption(f"{len(done)} completed · Direction: {score}")
    return done


def show_live_price():
    st.subheader("₿ BTC / USD")
    html = Path(__file__).with_name("live_price.html").read_text(encoding="utf-8")
    if hasattr(st, "iframe"):
        st.iframe(html, height=170, alt="Live Coinbase price and recent chart")
    else:
        from streamlit.components.v1 import html as embed_html
        embed_html(html, height=170)


@st.fragment(run_every="15s")
def main():
    try:
        price, candles = get_market_data()
        forecast, closes = build_forecast(price, candles)
        final_target = forecast[-1]["Predicted Price"]
        delta = final_target - price
        direction = "↑ UP" if delta > 0 else "↓ DOWN" if delta < 0 else "FLAT"
        # Experimental paper direction, not an executable contract quote.
        move = delta / price
        if move >= 0.0005:
            call, color = "↑ PAPER BUY UP", "green"
        elif move <= -0.0005:
            call, color = "↓ PAPER BUY DOWN", "red"
        else:
            call, color = "— WAIT", "gray"
        st.markdown(f"## :{color}[{call}]")
        st.caption("Research only · 15-minute BTC move · provisional 0.05% filter")
        st.metric("15-minute forecast", f"${final_target:,.2f}",
                  f"{delta:+,.2f} USD · {direction}")
        st.caption(f"Forecast reference: ${price:,.2f} · refreshes every 15 seconds")
        st.caption("Scalp signal: not available until contract-price data and paper exits are tested.")
    except Exception as error:
        forecast = None
        st.warning(f"Live prices unavailable. {error}")

    try:
        history_df = get_prediction_history()
        done = show_tracker(history_df, datetime.now(timezone.utc))
    except Exception as error:
        history_df = None
        st.warning(f"Tracker unavailable. {error}")

    if forecast:
        past = [round(value - price, 2) for value in closes[-30:]]
        future = [round(point["Predicted Price"] - price, 2) for point in forecast]
        chart = pd.DataFrame({
            "Recent": past + [0] + [None] * len(future),
            "Forecast": [None] * len(past) + [0] + future,
        }, index=pd.RangeIndex(-len(past), len(future) + 1, name="Minutes"))
        st.line_chart(chart, height=230, color=["#39A3ED", "#F59E0B"])
        st.caption("USD from spot · 0 min is now · Experimental Coinbase forecast")

        with st.expander("Market indicators and minute-by-minute forecast"):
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
            try:
                features = calculate_features(candles, datetime.now(timezone.utc).timestamp())
                st.caption("Candidate features · closed candles only · not yet used in forecasts")
                st.write(f"RSI (14, simple): {features['rsi_14']:.1f} · EMA 9/21 gap: {features['ema_9_21_gap_pct']:+.3f}%")
                v, r = features["volume_vs_20m"], features["range_position_pct"]
                if v is not None:
                    st.write(f"Volume versus prior 20 minutes: {v:.2f}×")
                if r is not None:
                    st.write(f"Prior 20-minute range position: {r:.1f}%")
            except ValueError as error:
                st.caption(f"Technical features unavailable: {error}")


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
                width="stretch"
            )

            st.divider()

    if history_df is not None and not history_df.empty:
        with st.expander("Performance and prediction history"):
            if not done.empty:
                model = done.model_error.mean()
                baseline = done.baseline_error.mean()
                st.write(f"Average error · Model \\${model:,.2f} · No change \\${baseline:,.2f}")
                st.caption("Lower is better. Results use Coinbase minute closes. "
                           "They do not measure Kalshi or Polymarket settlements.")

            ledger = history_df.iloc[::-1].copy()
            ledger["Target (Pacific)"] = pd.to_datetime(
                ledger.target_utc, utc=True, format="mixed"
            ).dt.tz_convert("America/Los_Angeles").dt.strftime("%b %d · %I:%M %p")
            ledger["Direction"] = ledger.direction_correct.astype(str).str.lower().map(
                {"true": "Correct", "false": "Incorrect"}
            ).fillna("Pending")
            ledger["Call"] = [
                "UP" if end > start else "DOWN" if end < start else "FLAT"
                for start, end in zip(ledger.starting_price, ledger.predicted_price)
            ]
            ledger = ledger.rename(columns={
                "starting_price": "Start ($)", "predicted_price": "Forecast ($)",
                "actual_price": "Actual ($)"
            })
            st.dataframe(
                ledger[["Target (Pacific)", "Call", "Direction", "Start ($)",
                        "Forecast ($)", "Actual ($)"]],
                hide_index=True
            )
            st.download_button(
                "Download full history", data=history_df.to_csv(index=False),
                file_name="btc_prediction_history.csv", mime="text/csv"
            )


show_live_price()
main()
