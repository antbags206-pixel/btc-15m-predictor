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


from concurrent.futures import ThreadPoolExecutor
from v2_data import coinbase_book, kraken_book, venue_snapshot, coinbase_trades
from research_signal import get_json
from v3 import trials


@st.cache_data(ttl=6, show_spinner=False)
def ticker(venue, window):
    jobs = {"cb":coinbase_book, "kr":kraken_book, "flow":coinbase_trades,
            "venue":lambda get,clock:venue_snapshot(venue,window,get,clock)}
    result = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = {k:pool.submit(fn,get_json,now) for k,fn in jobs.items()}
        for k,job in pending.items():
            try:
                result[k] = job.result()
            except Exception:
                continue
    return result


def display_tick(data, stamp, window, venue):
    if floor_window(stamp) != window:
        st.info("Window changed · refreshing")
        return
    def recent(t):
        return t and 0 <= (stamp-dt(t)).total_seconds() < 20
    def book(k):
        b = data.get(k,{})
        if recent(b.get("received")) and (not b.get("exchange_time") or recent(b["exchange_time"])):
            return b["mid"]
    cb, kr = book("cb"), book("kr")
    snap = data.get("venue",{})
    ref = snap.get("reference") if recent(snap.get("observed")) else None
    secs = int((window+timedelta(minutes=15)-stamp).total_seconds())
    st.caption(f"{venue} · BTC 15 MIN  /  {secs//60:02}:{secs%60:02} left  /  {pacific(stamp)}")
    spot = cb or kr
    if not spot or not ref:
        st.info("Waiting for a fresh market reference or exchange price")
        if spot:
            st.write(f"BTC proxy ${spot:,.2f}")
        return
    delta = spot-ref
    side = "UP" if delta>0 else "DOWN" if delta<0 else "TIED"
    color = {"UP":"green","DOWN":"red","TIED":"gray"}[side]
    st.markdown(f"## :{color}[{side}]  ·  ${abs(delta):,.2f} " + ("above" if delta>0 else "below" if delta<0 else "at target"))
    st.markdown(f"**${spot:,.2f}** {'Coinbase' if cb else 'Kraken'}  ·  Beat **${ref:,.2f}**")
    quote = snap["quotes"].get(side)
    ask = "Ask unavailable"
    if quote and recent(quote["received"]) and (not quote.get("exchange_time") or recent(quote["exchange_time"])):
        ask = f"{side} ask {quote['ask']*100:.1f}¢"
    agree = "One feed" if not cb or not kr else "Feeds agree" if (cb-ref)*(kr-ref)>0 else "Feeds split or tied"
    flow = data.get("flow",{})
    pressure = "Flow unavailable"
    if recent(flow.get("last")):
        pressure = f"Buy pressure {flow['pressure']:+.0%}"
    st.caption(f"{ask} · {agree} · {pressure}")
    st.caption("Leader by exchange midpoint · Simple forecast assumes this side holds. No model confidence implied.")


def five_minute_panel(history, stamp):
    checks = [r for r in history if r["checkpoint"] == 10]
    forward = [r for r in checks if r["v3"].get("forward_5m")]
    with st.container(border=True):
        st.markdown("**Experimental forecast · 5 min left**")
        current = floor_window(stamp)
        due = current + timedelta(minutes=10)
        last = checks[-1] if checks else None
        if last and dt(last["window_start_utc"]) == current and stamp < dt(last["target_utc"]):
            v = last["v3"]
            if v.get("trial31") and last["status"] == "pending":
                st.subheader(f"{v['side']} · locked at {100*v['ask']:.1f}¢ ask")
                st.caption(f"Recorded {pacific(dt(last['observed_utc']))} · Ends {pacific(dt(last['target_utc']))}")
            else:
                st.caption("No eligible priced call this window.")
        elif stamp < due:
            st.caption(f"Next checkpoint · {pacific(due)}")
        else:
            st.caption("No saved call available yet for this window.")
        st.caption("Follows the Coinbase leader at the checkpoint. Ask is the recorded price in cents per contract, not confidence. Separate from strict V3.")
        score = report(forward)[0]
        n = score["Settled"]
        st.write(f"New paper test · {n} settled · {score['Win rate']} correct")
        if n:
            st.write(f"Net {score['Net']} · ROI {score['ROI']}")
        st.caption("10 contracts per priced call including estimated fees and slippage. Earlier results excluded.")
        if forward:
            with st.expander("Last 10 test calls"):
                for row in reversed(forward[-10:]):
                    v = row["v3"]
                    outcome = row.get("official_outcome")
                    result = row["status"]
                    if result == "completed" and outcome in ("UP","DOWN"):
                        result = "Correct" if outcome == v["side"] else "Incorrect"
                    st.write(f"{pacific(dt(row['observed_utc']))} · {v['side']} · {result}")


@st.fragment(run_every="10s")
def render_v3():
    venue = st.radio("Venue", VENUES, horizontal=True, key="v3venue", label_visibility="collapsed")
    start = now()
    window = floor_window(start)
    with st.container(border=True):
        display_tick(ticker(venue,window),now(),window,venue)
    try:
        rows, models = load_rows(), load_models()
    except (ValueError, KeyError, OSError, TypeError):
        st.warning("Paper decisions paused · History unavailable")
        return
    current = now()
    window = floor_window(current)
    minute = current.minute % 15
    history = sorted([r for r in rows if r["platform"]==venue and r.get("v3")],
                     key=lambda r:r["observed_utc"])
    five_minute_panel(history, current)
    live = history[-1] if history and fresh(history[-1], current) else None
    preview = False
    if not live and minute in (10,13) and current.second<25:
        prior = [r for r in rows if r["window_start_utc"]==window.isoformat() and r["checkpoint"]<minute]
        try:
            live = next((r for r in live_preview(window.isoformat(),minute,models,prior)
                         if r["platform"]==venue and r.get("v3")),None)
            preview = True
        except Exception:
            st.caption("Live preview unavailable")
    stamp = now()
    upcoming = next(window+timedelta(minutes=i) for i in (10,13,25,28,40) if window+timedelta(minutes=i)>stamp)
    st.markdown("**Strict V3 paper decisions** · 5 and 2 min left")
    if fresh(live,stamp):
        v = live["v3"]
        if v["entry"]:
            st.success(f"Paper entry · {v['side']} · Net edge {v['edge']*100:.1f}¢")
        else:
            st.info("SKIP · " + " · ".join(v["reasons"]))
        st.caption(("Preview only" if preview else "Saved") + " · " + pacific(dt(live["observed_utc"])))
    else:
        st.caption("Waiting for next check · " + pacific(upcoming))
    if history:
        latest = history[-1]
        v = latest["v3"]
        st.write("Last saved · " + (v["side"] if v["entry"] else "SKIP") + " · " + pacific(dt(latest["observed_utc"])))
        st.caption(" · ".join(v["reasons"]) or "Passed all checks")
    left = st.radio("History · time left", (5,2),format_func=lambda x:f"{x} min",horizontal=True,key="v3left")
    minute = 15-left
    subset = [r for r in rows if r["platform"]==venue and r["checkpoint"]==minute]
    settled = [r for r in subset if r["status"]=="completed" and r.get("official_outcome") in ("UP","DOWN")
               and r.get("cb_direction") in ("UP","DOWN")]
    if settled:
        hits = sum(r["cb_direction"]==r["official_outcome"] for r in settled)
        st.write(f"Historical leader · **{hits/len(settled):.1%}** correct ({hits}/{len(settled)})")
        st.caption("All settled Coinbase leads at this checkpoint. Historical frequency only.")
    model = models.get(key(venue,minute))
    n = sum(eligible(r) for r in subset)
    if not model:
        st.progress(min(n/MIN_WINDOWS,1.),text=f"Model warmup · {n}/{MIN_WINDOWS} eligible windows")
    elif not model["enabled"]:
        st.warning(model["reason"])
    else:
        st.caption("Validated model · Paper only")
    saved = [r for r in history if r["checkpoint"]==minute]
    with st.expander("Recent decisions"):
        count = len({r["window_start_utc"] for r in saved if r["v3"]["entry"] and r["status"]=="completed"})
        st.caption(f"{count} of 300 distinct settled strict paper windows · Research goal")
        for r in saved[-10:][::-1]:
            v = r["v3"]
            st.write(f"{pacific(dt(r['observed_utc']))} · Leader {v.get('side','—')} · {r.get('official_outcome') or r['status']}")
            st.caption("SKIP · "+" · ".join(v["reasons"]) if not v["entry"] else "Paper "+v["side"])
    with st.expander("Forward tests · both horizons"):
        st.caption("New V3.1 observations only. A and B combine both checkpoints. C and D follow priced leaders. Each simulation holds 10 contracts to settlement. Fees and slippage included. Overlapping results cannot be added.")
        st.dataframe(trials(history),hide_index=True)
        st.caption("B requires exchange agreement, no observed flip, ask ≤86¢ and 4/6 points. Trend counts twice, momentum, flow and both books once each. Lead cutoffs use one-minute volatility. B/C/D are comparisons only.")
    with st.expander("Price ranges and reversal warnings"):
        st.dataframe(report(saved),hide_index=True)
        st.caption("V3 history at the selected horizon. Strict entries require a validated model, 70% confidence, 5¢ net edge and all filters. No real orders.")
    with st.expander("Lead estimate · research only"):
        from v3 import benchmark_score
        latest = next((r for r in reversed(saved) if r.get("benchmark")), None)
        if latest:
            b = latest["benchmark"]
            st.caption(f"Last saved · {pacific(dt(latest['observed_utc']))} · {left} min left")
            st.write(f"**{b['side']} {b['strength']:.1%}** · Uncalibrated")
            if b["change"] is not None:
                st.caption(f"{b['change']*100:+.1f} points for this side since {15-b['prior_checkpoint']} min left")
            st.caption("No eligible quote" if b["edge"] is None else
                       f"Estimate minus cost · {b['edge']*100:+.1f}¢ per contract")
        else:
            st.caption("Waiting for the first fresh checkpoint")
        st.caption("Assumes normal price moves using Coinbase volatility and time left. Independent of strict entries.")
        score = benchmark_score(saved)
        if score:
            n, model, market, count, net = score
            st.write(f"Brier score · {n} settled · Lower is better")
            st.write(f"Lead {model:.4f} · Market {market:.4f}")
            st.caption(f"{count} simulations · ${net:,.2f} net · 10 contracts each including fees and slippage. Requires same leader, steady or rising estimate and ≥5¢ estimated edge.")
