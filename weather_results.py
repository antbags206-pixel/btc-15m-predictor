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
        + (f" · ${closed.cost.sum():,.2f} settled cost · {closed.pnl.sum()/closed.cost.sum():+.1%} ROI" if len(closed) and closed.cost.sum() else "")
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


EXPERIMENT_URL = "https://raw.githubusercontent.com/antbags206-pixel/btc-15m-predictor/main/weather_experiment.json"


@st.cache_data(ttl=300, show_spinner=False)
def load_experiment():
    r = requests.get(EXPERIMENT_URL, timeout=10)
    r.raise_for_status()
    return r.json()


def render_experiment():
    from weather_experiment import summary, MIN_DAYS, VERSION
    st.markdown("**Weather research experiment · 50–69¢**")
    st.caption(
        "Separate forward-only cohorts. Original paper ledger above remains unchanged. "
        "Both new cohorts freeze the same day-before forecast and use fresh matching bids/asks, "
        "10 simulated shares, the existing stress ≥5-point filter and estimated fees."
    )
    try:
        data = load_experiment()
        if data["version"] != VERSION:
            raise ValueError("Experiment version mismatch")
        if not data["updated"]:
            st.info("Waiting for first experiment run. No historical trades are backfilled.")
            return
        stamp = datetime.fromisoformat(data["updated"])
        snapshots = list(data["snapshots"].values())
        stats = []
        for name, label in (("price_only", "Price filter · raw"),
                            ("calibrated", "Price filter · corrected")):
            m = summary(data["trades"][name])
            stats.append({
                "Cohort": label,
                "Compared events": len(data["seen"][name]["compared"]),
                "Eligible events": len(data["seen"][name]["eligible"]),
                "Entries": m["entries"], "Settled": m["settled"], "Open": m["open"],
                "Wins": m["wins"], "Losses": m["losses"], "Splits": m["splits"],
                "Win %": round(m["win_rate"]*100, 2) if m["win_rate"] is not None else None,
                "Settled cost ($)": round(m["cost"], 2), "Net ($)": round(m["net"], 2),
                "ROI %": round(m["roi"]*100, 2) if m["roi"] is not None else None,
                "Open cost ($)": round(m["open_cost"], 2),
            })
        pacific = "America/Los_Angeles"
        st.caption(
            f"Started {pd.Timestamp(data['started']).tz_convert(pacific):%b %d, %I:%M %p %Z} · "
            f"Last check {pd.Timestamp(stamp).tz_convert(pacific):%b %d, %I:%M %p %Z}."
        )
        if datetime.now(timezone.utc) - stamp > timedelta(hours=2):
            st.warning("Experiment has not updated in over two hours.")
        if data.get("issues"):
            st.caption(f"{data['issues']} observation, scan, or fill checks skipped on the last run.")
        st.dataframe(stats, hide_index=True)
        st.caption("Unique events within each cohort. Cohorts can overlap; do not add them together. No realized results for open trades.")
        raw_ready = [t for t in data["trades"]["price_only"] if t["prior_days"] >= MIN_DAYS]
        if raw_ready:
            m = summary(raw_ready)
            roi = f"{m['roi']:+.1%}" if m["roi"] is not None else "not settled"
            st.caption(f"Raw-price subset at calibration-ready station/days: {m['entries']} entries, "
                       f"{m['settled']} settled, ${m['net']:+.2f} net, {roi} ROI. "
                       "Compare this contemporaneous subset to corrected entries, not the warm-up period.")
        verified = [s for s in snapshots if s.get("observed") is not None]
        corrected = [s for s in verified if s.get("correction") is not None]
        ready = {(s["station"],s["kind"]) for s in snapshots if s.get("correction") is not None}
        st.caption(
            f"Airport calibration: {len(snapshots)} frozen station-days/high-low pairs · "
            f"{len(verified)} verified against routine METARs · "
            f"{sum(bool(s.get('expired')) for s in snapshots)} expired/incomplete · "
            f"{len(ready)} station/high-low combinations activated."
        )
        if not ready:
            st.info(f"Corrected cohort is warming up. Each station/high-low combination needs {MIN_DAYS} prior verified days; no synthetic correction or fallback entries.")
        if corrected:
            # Paired, forward-only error comparison on exactly the same verified
            # forecasts; correction was frozen before the target day.
            for i, model in enumerate(("gfs", "ecmwf")):
                raw = sum(abs(s["observed"] - s[model+"_median"]) for s in corrected)/len(corrected)
                adj = sum(abs(s["observed"] - s[model+"_median"] - s["correction"][i]) for s in corrected)/len(corrected)
                st.caption(f"{model.upper()} paired median temperature error: raw {raw:.2f}°C · corrected {adj:.2f}°C ({len(corrected)} verified station-days/high-low pairs).")
        with st.expander("Experiment rules and entry history"):
            st.write(
                "The first complete paired forecast on the preceding station-local day is frozen. "
                "Only actual routine METAR temperatures with ≥22 of 24 hourly bins, both endpoints "
                "and no gap over two hours count as a verified observation. The correction is separate "
                "for each model, station and high/low: the median residual from up to 28 prior verified "
                "days inside a 42-day window, clipped to ±2°C. No future outcomes or retrospective "
                "forecasts enter the fit. Actual trading outcomes still come from the venue's official "
                "settlement, not METAR-derived guesses."
            )
            history = []
            for name in ("price_only", "calibrated"):
                for t in data["trades"][name]:
                    history.append({"cohort": name, "entered": t["entered"], "city": t["city"],
                                    "day": t["day"], "kind": t["kind"], "side": t["side"],
                                    "outcome": t["outcome"], "price": t["price"],
                                    "fee": t["fee"], "cost": t["cost"], "status": t["status"],
                                    "pnl": t["pnl"], "prior days": t["prior_days"],
                                    "correction °C": str(t["bias_c"]), "market": t["event"]})
            if history:
                frame = pd.DataFrame(history).sort_values("entered", ascending=False)
                st.dataframe(frame, hide_index=True, column_config={"market": st.column_config.LinkColumn()})
                st.download_button("Download experiment trades", frame.to_csv(index=False),
                                   "weather_experiment.csv", "text/csv")
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        st.caption("Experiment results unavailable. The original ledger and live scan are separate.")
