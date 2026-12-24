"""Dashboard summary for simulated entries only."""

from datetime import datetime, timezone, timedelta
import pandas as pd
import requests
import streamlit as st

URL = "https://raw.githubusercontent.com/antbags206-pixel/btc-15m-predictor/main/weather_paper.json"


@st.cache_data(ttl=300, show_spinner=False)
def load():
    r = requests.get(URL, timeout=10)
    r.raise_for_status()
    return r.json()


def grouped(closed, group):
    data = closed.copy()
    data["win"] = data.status.map({"Won": 1, "Lost": 0})
    data["decided"] = data.win.notna().astype(int)
    result = data.groupby(group, observed=True).agg(
        Trades=("cost", "size"),
        Decided=("decided", "sum"),
        Wins=("win", "sum"),
        Net=("pnl", "sum"),
        Cost=("cost", "sum"),
    )
    result["Win %"] = 100 * result.Wins / result.Decided.replace(0, float("nan"))
    result["ROI %"] = 100 * result.Net / result.Cost
    return (
        result.drop(columns=["Cost", "Wins", "Decided"])
        .sort_values("ROI %", ascending=False)
        .round(2)
        .reset_index()
    )


def render():
    st.markdown("**Weather paper trading**")
    try:
        data = load()
        if not data["updated"]:
            st.caption("Waiting for the first hourly scan.")
            return
        stamp = datetime.fromisoformat(data["updated"])
        frame = pd.DataFrame(data["trades"])
    except (requests.RequestException, ValueError, TypeError, KeyError):
        st.caption("Paper results unavailable. The live watchlist runs separately.")
        return
    pacific = "America/Los_Angeles"
    st.caption(
        f"Hourly · Last check {pd.Timestamp(stamp).tz_convert(pacific):%b %d, %I:%M %p %Z} · Simulated only"
    )
    if datetime.now(timezone.utc) - stamp > timedelta(hours=2):
        st.warning("Paper results are over two hours old.")
    if data.get("issues"):
        st.caption(
            f"{data['issues']} checks skipped in the last run. See Weather paper trading in GitHub Actions."
        )
    if frame.empty:
        st.caption("No simulated fills yet.")
        return
    frame["Entered (PT)"] = pd.to_datetime(
        frame.entered, utc=True, format="ISO8601"
    ).dt.tz_convert(pacific)
    frame["Entry ¢"] = (100 * frame.price).round(2)
    closed = frame[frame.status != "Open"].copy()
    wins = (closed.status == "Won").sum()
    decided = wins + (closed.status == "Lost").sum()
    a, b, c = st.columns(3)
    a.metric("Open", len(frame) - len(closed))
    b.metric("Win rate", f"{wins/decided:.1%}" if decided else "—")
    c.metric("Net after fees", f"${closed.pnl.sum():,.2f}" if len(closed) else "—")
    st.caption(
        f"{len(closed)} settled · {wins} wins · {decided-wins} losses · {len(closed)-decided} splits"
    )
    with st.expander("Trade history and breakdowns"):
        st.caption(
            "10 simulated shares at the observed ask, one entry per event. Estimated taker fees included. Actual fills may differ. Open trades are excluded from returns. Splits are excluded from win rate."
        )
        if len(closed):
            closed["Price"] = pd.cut(
                closed["Entry ¢"],
                [0, 20, 40, 60, 80, 100],
                right=False,
                labels=["<20¢", "20–<40¢", "40–<60¢", "60–<80¢", "80–<100¢"],
            )
            closed["Hour (PT)"] = closed["Entered (PT)"].dt.strftime("%H:00")
            closed["City"] = closed.city
            choice = st.radio(
                "Compare by", ["City", "Price", "Hour (PT)"], horizontal=True
            )
            st.dataframe(grouped(closed, choice), hide_index=True)
            st.caption(
                "Ranked by return on settled cost. Small samples can be misleading. Entry hours reflect the scan schedule."
            )
        else:
            st.caption(
                "City, price and Pacific entry hour comparisons appear after settlement."
            )
        st.dataframe(
            frame.iloc[::-1][
                [
                    "Entered (PT)",
                    "city",
                    "day",
                    "kind",
                    "outcome",
                    "side",
                    "Entry ¢",
                    "status",
                    "pnl",
                    "event",
                ]
            ],
            hide_index=True,
            column_config={
                "event": st.column_config.LinkColumn("Market"),
                "pnl": "Net ($)",
            },
        )
        st.download_button(
            "Download paper trades",
            frame.to_csv(index=False),
            "weather_paper.csv",
            "text/csv",
        )
