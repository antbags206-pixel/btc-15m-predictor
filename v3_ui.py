"""Read-only Streamlit view for forward V3 experiments."""
from datetime import timedelta
from zoneinfo import ZoneInfo

import streamlit as st
from platform_settlement_collector import now, dt, floor_window
from v2_data import VENUES
from v2_model import eligible, key, MIN_WINDOWS
from v2_tracker import load_rows, load_models
from v2_ui import live_preview
from v3 import fresh, report


def pacific(t):
    return t.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%b %d · %I:%M:%S %p %Z")


@st.fragment(run_every="10s")
def render_v3():
    st.subheader("BTC V3 · Selective entries")
    st.caption("Paper only · 10 contracts held to official settlement · No orders sent")
    venue = st.radio("Venue", VENUES, horizontal=True, key="v3venue")
    try:
        rows, models = load_rows(), load_models()
    except (ValueError, KeyError, OSError, TypeError):
        st.warning("SKIP · History or model unavailable")
        return
    current = now()
    window = floor_window(current)
    minute = current.minute % 15
    recent = [r for r in rows if r["window_start_utc"] == window.isoformat()]
    live = next((r for r in recent if r["platform"] == venue and r["checkpoint"] == minute and r.get("v3")), None)
    preview = False
    if not live and minute in (10, 13) and current.second < 25:
        try:
            samples = live_preview(window.isoformat(), minute, models,
                                   [r for r in recent if r["checkpoint"] < minute])
            live = next((r for r in samples if r["platform"] == venue and r.get("v3")), None)
            preview = True
        except Exception:
            st.caption("Preview unavailable. Saved results are unaffected.")
    stamp = now()
    upcoming = next(window+timedelta(minutes=i) for i in (10,13,25,28,40)
                    if window+timedelta(minutes=i) > stamp)
    with st.container(border=True):
        st.caption(f"{venue} · Checked {pacific(stamp)}")
        if fresh(live, stamp):
            v = live["v3"]
            if v["entry"]:
                st.success(f'{v["side"]} · PAPER ENTRY · {live["minutes_remaining"]} min checkpoint')
            else:
                st.info("SKIP · " + " · ".join(v["reasons"]))
            a,b,c = st.columns(3)
            a.metric("Leader", v["side"])
            b.metric("Ask", f'{live["quotes"][v["side"]]["ask"]*100:.1f}¢')
            c.metric("Net edge", f'{v["edge"]*100:+.1f}¢' if "edge" in v else "—")
            st.caption(" · ".join([f'Coinbase {live["cb_direction"]}', f'Kraken {live["kr_direction"]}',
                        f'Lead {v["strength"]:.1f}σ',
                        f'Leader estimate {v["confidence"]:.1%}' if "confidence" in v else "No validated estimate",
                        f'All-in {v["unit"]*100:.1f}¢' if "unit" in v else "Unpriced"]))
            st.caption(("Unsaved preview" if preview else "Recorded") + " · " + pacific(dt(live["observed_utc"])) +
                       " · Valid for at most 20 seconds from quote receipt")
        else:
            st.info("SKIP · No fresh checkpoint quote")
        st.caption("Next checkpoint " + pacific(upcoming) + " · Live panel watches both horizons")
    left = st.radio("Review results by minutes remaining", (5,2), horizontal=True, key="v3left")
    checkpoint = 15-left
    subset = [r for r in rows if r["platform"] == venue and r["checkpoint"] == checkpoint]
    model = models.get(key(venue, checkpoint))
    if not model:
        n = sum(eligible(r) for r in subset)
        st.caption(f"Model warmup · {n}/{MIN_WINDOWS} eligible V2 windows · Filters tracked without entries")
        st.progress(min(n/MIN_WINDOWS, 1.0))
    elif not model["enabled"]:
        st.warning("Model disabled · " + model["reason"])
    else:
        st.caption("Frozen V2 probability model · Forward V3 filters")
    history = sorted((r for r in subset if r.get("v3",{}).get("version")==1),key=lambda r:r["observed_utc"])
    settled = [r for r in history if r["status"]=="completed" and r.get("official_outcome") in ("UP","DOWN")]
    entries = [r for r in settled if r["v3"]["entry"]]
    n = len({r["window_start_utc"] for r in entries})
    st.markdown(f"**{venue} · {left} min left**")
    st.caption(f"{len(history)} saved checkpoints · {len(settled)} settled · {n} distinct settled paper windows")
    st.progress(min(1., n/300))
    st.caption("Research goal · 300 distinct entries over multiple weeks per test. No automatic switch to real money.")
    summary = report(history)
    st.dataframe(summary[:3], hide_index=True)
    st.caption("Filters only excludes the model gate. Results include estimated fees and slippage. Groups overlap and should never be added.")
    with st.expander("Entry prices and reversal warnings"):
        st.caption("All eligible priced leaders, including skips. Warnings flag conflicting signals or a weakening lead when a prior observation exists.")
        if summary[3:]:
            st.dataframe(summary[3:], hide_index=True)
        else:
            st.write("Waiting for priced settlements.")
    with st.expander("Rules and recent decisions", expanded=True):
        st.write("Follow the leader at 5 or 2 minutes left. Require a closed lead of at least 2× recent one-minute volatility, a supportive 20-minute average, five-minute momentum, matching exchange direction, both books and trade flow. Skip observed flips or shrinking leads.")
        st.write("Maximum ask 86¢ · Minimum model confidence 70% · Minimum edge 5¢ after costs. Previews never count toward the ledger.")
        if not history:
            st.caption("Waiting for the first scheduled V3 capture.")
        else:
            st.dataframe([{"Pacific":pacific(dt(r["observed_utc"])),
                           "Decision":v["side"] if v["entry"] else "SKIP",
                           "Reason":" · ".join(v["reasons"]) or "Passed",
                           "Ask":v.get("ask"),"Cost":v.get("unit"),"Edge":v.get("edge"),
                           "Result":r.get("official_outcome") or r["status"]}
                          for r in history[-20:][::-1] for v in [r["v3"]]],hide_index=True)
