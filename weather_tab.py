"""Read-only Polymarket research, loaded only on the Weather tab."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import weather_scan as wx
import weather_results

PACIFIC = ZoneInfo("America/Los_Angeles")


@st.cache_data(ttl=300, show_spinner=False)
def markets():
    rows = wx.discover()
    return rows, datetime.now(PACIFIC)


@st.cache_data(ttl=86400, show_spinner=False)
def locations():
    return wx.stations()


@st.cache_data(ttl=1800, max_entries=4, show_spinner=False)
def models(ids):
    sites = locations()
    return (
        wx.forecasts(ids, sites, "gfs_seamless"),
        wx.forecasts(ids, sites, "ecmwf_ifs025"),
    )


def inspect_market(picks):
    options = {r["ID"]: r for r in picks}

    def label(key):
        r = options[key]
        return f"{r['Event']} · {r['Side']} on {r['Outcome']}"

    selected = st.selectbox("Inspect a candidate", list(options), format_func=label)
    row = options[selected]
    st.markdown(f"[Market rules]({row['Link']}) · {row['Station']} · {row['Day']}")
    st.write(
        f"**{row['Side']} at {row['Ask ¢']:g}¢** indicated · "
        f"GFS {row['GFS %']:g}% · ECMWF {row['ECMWF %']:g}%"
    )
    st.caption(
        f"Smaller model gap {row['Gap (pt)']:+g} points after estimated fee. "
        f"Worst gap after ±1°C shift {row['Stress (pt)']:+g} points."
    )
    if st.button("Check live ask"):
        try:
            price, size, ts = wx.check_book(row)
            stamp = datetime.fromtimestamp(ts, PACIFIC)
            gap = row["Stress (pt)"] + row["Ask ¢"] - 100 * price

            def fee(p):
                return 100 * row["Fee rate"] * p * (1 - p)

            gap += fee(row["Ask ¢"] / 100) - fee(price)
            st.write(
                f"{stamp:%I:%M:%S %p %Z} · {price*100:g}¢ for {size:g} shares · "
                f"Adjusted stress gap {gap:+.1f} points"
            )
            if gap < 5:
                st.info("This ask no longer clears the screen.")
        except (
            wx.requests.RequestException,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ):
            st.warning(
                "No fresh matching order book with an available ask. Skip this quote."
            )


@st.fragment(run_every="5m")
def render_weather():
    st.subheader("Weather markets")
    weather_results.render()
    weather_results.render_experiment()
    st.caption("Polymarket · Research only · Refreshes every 5 minutes while open")
    try:
        with st.spinner("Reading active weather markets…"):
            rows, stamp = markets()
        if not rows:
            st.warning("No active Weather contracts returned. Coverage is unverified.")
            return
    except (wx.requests.RequestException, ValueError, TypeError, KeyError, OSError):
        st.warning("Could not load the full market list. Try again in a few minutes.")
        return

    ids = tuple(sorted({r["Station"] for r in rows if r["Station"]}))
    scored = []
    covered = 0
    try:
        if ids:
            with st.spinner("Comparing airport forecasts…"):
                gfs, ecmwf = models(ids)
                covered = len(gfs.keys() & ecmwf.keys())
                scored = wx.analyze(rows, gfs, ecmwf, datetime.now(timezone.utc))
    except (wx.requests.RequestException, ValueError, TypeError, KeyError, OSError):
        st.warning(
            "Forecast comparison unavailable. The market directory is still available."
        )
    if covered < len(ids):
        st.warning(
            "Some station forecasts are unavailable. Unmatched contracts are skipped."
        )

    best = {}
    for row in scored:
        if row["Stress (pt)"] >= 5:
            best.setdefault(row["Link"], row)
    picks = list(best.values())
    a, b, c = st.columns(3)
    a.metric("Contracts", f"{len(rows):,}")
    b.metric("Compared", len(scored))
    c.metric("Watchlist", len(picks))
    st.caption(
        f"Markets fetched {stamp:%b %d, %I:%M %p %Z} · Both models at "
        f"{covered}/{len(ids)} matched stations · Forecasts cached for 30 minutes"
    )
    st.markdown("**Temperature watchlist**")
    st.caption(
        "One outcome per event with at least a 5-point gap after stress testing. "
        "Model agreement can still be wrong. These gaps are uncalibrated."
    )
    if picks:
        st.dataframe(
            pd.DataFrame(picks)[["Event", "Outcome", "Side", "Ask ¢", "Stress (pt)"]],
            hide_index=True,
            height=min(250, 38 + 35 * len(picks)),
        )
        inspect_market(picks)
    else:
        st.info("No qualifying comparisons in this scan.")

    with st.expander("All weather contracts"):
        frame = pd.DataFrame(rows).drop(columns=["Tokens", "Condition"])
        if scored:
            cols = [
                "ID",
                "Side",
                "Ask ¢",
                "GFS %",
                "ECMWF %",
                "Gap (pt)",
                "Stress (pt)",
            ]
            frame = frame.merge(pd.DataFrame(scored)[cols], on="ID", how="left")
        st.caption(
            "Bid and Ask are Yes prices in dollars. Blank scores mean no comparison."
        )
        query = st.text_input("Filter by question or station")
        view = frame[
            (frame["Question"].fillna("") + " " + frame["Station"]).str.contains(
                query, case=False, regex=False
            )
        ]
        st.dataframe(
            view, hide_index=True, column_config={"Link": st.column_config.LinkColumn()}
        )
        st.download_button(
            "Download full scan", frame.to_csv(index=False), "weather.csv", "text/csv"
        )
    with st.expander("How to test for an edge"):
        st.write(
            "We scan active Polymarket Weather contracts. Only future local days with "
            "matching METAR station rules and at least 20 complete hourly forecasts per "
            "model qualify. We round each member’s high or low to the contract unit. "
            "Grid forecasts can differ from airport observations. Even 100% agreement "
            "can miss the result."
        )
        st.write(
            "We require open orders, metadata updated within 15 minutes and a spread "
            "of 5¢ or less. We compare Yes at the ask and No at one minus the bid, "
            "including estimated taker fees. Stress uses the lowest member share "
            "across both models and shifts of −1, 0 and +1°C. Verify the live ask. "
            "Slippage and settlement corrections can erase the gap."
        )
        st.write(
            "Paper test one pick per event at the available price and size. "
            "Compare net results after fees against final settlements on new days "
            "before drawing conclusions. The separate paper ledger simulates fills only."
        )
        st.markdown(
            "[Polymarket](https://polymarket.com/weather) · "
            "[Open-Meteo](https://open-meteo.com/) · "
            "[Aviation Weather Center](https://aviationweather.gov/)"
        )
