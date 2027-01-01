
import streamlit as st
import requests
import pandas as pd
import math
from datetime import datetime, timezone, timedelta
from research_signal import (floor_window, market_snapshot, features, probability,
                             evaluate_signal, transition, load_model)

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

    spot_time = datetime.now(timezone.utc)

    candle_response = requests.get(
        COINBASE_CANDLES,
        params={
            "granularity": 60,
            "start": (spot_time - timedelta(minutes=100)).isoformat(),
            "end": spot_time.isoformat()
        },
        headers=headers,
        timeout=15
    )
    candle_response.raise_for_status()

    candles = candle_response.json()

    if not isinstance(candles, list) or len(candles) < 20:
        raise ValueError("Not enough candle data received.")

    candles = sorted(candles, key=lambda candle: candle[0])

    return price, candles, spot_time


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
        oldest = pd.to_datetime(pending.target_utc, utc=True).min()
        if (now - oldest).total_seconds() > 1800:
            st.warning("A pending result is over 30 minutes late. Check GitHub Actions.")
    else:
        st.caption("No active prediction.")

    done = history[history.status == "completed"].dropna(
        subset=["model_error", "baseline_error", "actual_price"]
    )
    if "price_utc" in done and done.price_utc.notna().any():
        prior = done.price_utc.isna().sum()
        done = done[done.price_utc.notna()]
        st.caption(f"Last closed Coinbase minute at or before target · {prior} older results excluded from this score.")
        st.caption(f"Average price horizon {done.price_horizon_min.mean():.2f} min · Checked {done.check_delay_sec.mean():.0f}s after target on average")
    if done.empty:
        st.caption("Waiting for the first completed forecast.")
    else:
        hits = done.direction_correct.astype(str).str.lower().map({"true": 1, "false": 0}).dropna()
        score = f"{int(hits.sum())} of {len(hits)} correct ({hits.mean():.0%})" if len(hits) else "Direction unavailable"
        st.caption(f"{len(done)} completed · Direction: {score}")
    return done


@st.cache_data(ttl=10, show_spinner=False)
def read_contract(platform, window):
    return market_snapshot(platform, window)


@st.cache_data(show_spinner=False)
def read_signal_model(platform):
    return load_model(platform)


def render_research_signal(price, candles, spot_time):
    st.markdown("#### Research signal")
    platform = st.radio("Platform", ("Kalshi", "Polymarket"), horizontal=True,
                        label_visibility="collapsed", key="signal_platform")
    with st.expander("Paper signal settings"):
        min_prob = st.slider("Minimum estimated probability", 50, 95, 70, 5, key="signal_prob") / 100
        min_gap = st.slider("Minimum probability minus ask (percentage points)", 0, 25, 5, 1, key="signal_gap") / 100
        st.caption("Illustrative adjustable filter; not validated against historical contract prices or fees.")
    try:
        started = datetime.now(timezone.utc)
        window = floor_window(started)
        snap = read_contract(platform, window)
        now = datetime.now(timezone.utc)
        quote_at = datetime.fromisoformat(snap["quote_at"])
        if (floor_window(now) != window or snap["window"] != window.isoformat()
            or not 0 <= (now-quote_at).total_seconds() <= 30
            or not 0 <= (now-spot_time).total_seconds() <= 40):
            raise ValueError("Snapshot is stale; waiting for fresh data.")
        f = features(candles, snap["reference"], window, now)
        model = read_signal_model(platform)
        p_up = probability(model, f)
        signal = evaluate_signal(p_up, snap["asks"], min_prob, min_gap, price, snap["reference"])
        target = pd.Timestamp(window + pd.Timedelta(minutes=15)).tz_convert("America/Los_Angeles")
        left = max(0, int((target.to_pydatetime()-now).total_seconds()))
        st.caption(f"Coinbase lead · {signal['leader']} · Opening reference USD {snap['reference']:,.2f} · {left//60}:{left%60:02d} remaining")
        col1,col2=st.columns(2)
        for side,col in (("UP",col1),("DOWN",col2)):
            ask=snap["asks"].get(side)
            col.metric(f"{side} estimate",f"{signal['probabilities'][side]:.0%}",
                       f"Ask {ask*100:.1f}¢" if ask is not None else "Ask unavailable",delta_color="off")
        state_key="signal_state_"+platform
        filter_window = f"{snap['market_id']}|{min_prob:.2f}|{min_gap:.2f}"
        state,event=transition(st.session_state.get(state_key),filter_window,signal,now)
        st.session_state[state_key]=state
        if signal["watch"]:
            side=signal["watch"];gap=signal["gaps"][side]
            st.success(f"PAPER WATCH: {side} · model minus ask {gap*100:+.1f} pt")
        else:
            st.info("No paper signal")
        if event:
            st.toast(event,icon="⚠️")
        if state.get("last_event"):
            event_time=pd.Timestamp(state["event_at"]).tz_convert("America/Los_Angeles").strftime("%I:%M:%S %p")
            st.warning(f"Last alert at {event_time} PT · {state['last_event']}")
        st.caption("Historical model estimate from last closed minute. Not a proven edge; fees excluded, no orders. "
                   "Reversal warnings work while this page is active.")
    except Exception as error:
        st.info(f"Research signal unavailable: {error}")
        st.caption("No signal on stale or missing prices.")


@st.fragment(run_every="15s")
def main():
    st.subheader("₿ BTC / USD · 15 min")
    try:
        price, candles, spot_time = get_market_data()
        forecast, closes = build_forecast(price, candles)
        final_target = forecast[-1]["Predicted Price"]
        delta = final_target - price
        direction = "↑ UP" if delta > 0 else "↓ DOWN" if delta < 0 else "FLAT"
        st.metric("Coinbase spot", f"${price:,.2f}")
        st.metric("Live 15-minute forecast", f"${final_target:,.2f}",
                  f"{delta:+,.2f} USD · {direction}")
    except Exception as error:
        forecast = None
        st.warning(f"Live prices unavailable. {error}")

    if forecast:
        render_research_signal(price, candles, spot_time)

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
        st.caption("USD from spot · 0 min is now · Legacy momentum benchmark only · See BTC V3 for paper decisions")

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
            if "price_utc" in ledger:
                ledger["Price (PT)"] = pd.to_datetime(
                    ledger.price_utc, utc=True, format="mixed"
                ).dt.tz_convert("America/Los_Angeles").dt.strftime("%I:%M %p").fillna("—")
                ledger["Delay (s)"] = ledger.check_delay_sec
            else:
                ledger["Price (PT)"] = ledger["Delay (s)"] = "—"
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
                        "Forecast ($)", "Actual ($)", "Price (PT)", "Delay (s)"]],
                hide_index=True
            )
            st.download_button(
                "Download full history", data=history_df.to_csv(index=False),
                file_name="btc_prediction_history.csv", mime="text/csv"
            )


st.markdown("""<style>
.block-container {padding-top:3.7rem;max-width:48rem}
@media(max-width:600px){
.block-container {padding-inline:1rem}
[data-testid="stMetricValue"] {font-size:1.35rem}
h1,h2,h3 {overflow-wrap:anywhere}
}
</style>""",unsafe_allow_html=True)
page = st.selectbox("Dashboard", ["BTC · Live prediction", "BTC V3 · Research", "Weather", "Strategy Lab",
                                 "Live tape", "BTC V2", "Bitcoin · Original"],
                    label_visibility="collapsed", key="dashboard_live32")
if page == "BTC · Live prediction":
    from btc_live import render_live
    render_live()
elif page == "BTC V3 · Research":
    from v3_ui import render_v3
    render_v3()
elif page == "BTC V2":
    from v2_ui import render_v2
    render_v2()
elif page == "Live tape":
    from live_tape_ui import render_live_tape
    render_live_tape()
elif page == "Weather":
    from weather_tab import render_weather
    render_weather()
elif page == "Strategy Lab":
    from lab_ui import render_lab
    render_lab()
else:
    main()
