"""V2 research dashboard: show only forward, fresh checkpoint values."""
import streamlit as st
from datetime import timedelta
from v2_tracker import load_rows,load_models,capture
from v2_model import MIN_WINDOWS,eligible,key,forward_results
from v2_data import VENUES,CHECKPOINTS,SHARES
from platform_settlement_collector import now,dt,floor_window

def pct(x):
    return "—" if x is None else f"{x:.1%}"

def dollars(x):
    return "—" if x is None else f"${x:,.2f}"

@st.cache_data(ttl=10,show_spinner=False)
def live_preview(window_iso,minute,models,prior):
    # Only invoked during a real checkpoint; never persisted. GitHub's regular
    # collector is the sole source of forward paper trades and performance.
    current=now()
    if floor_window(current).isoformat()!=window_iso or current.minute%15!=minute or current.second>=25:
        return []
    work=list(prior)
    before=len(work)
    capture(work,models)
    return work[before:]

@st.fragment(run_every="15s")
def render_v2():
    st.subheader("₿ BTC V2 · Order-flow research")
    st.caption("Separate experiment · no live orders · fixed 10, 5 and 2 minutes remaining")
    try:
        rows=load_rows();models=load_models()
    except (OSError,ValueError,KeyError,TypeError) as exc:
        st.warning(f"V2 data unavailable: {exc}. No signal.")
        return
    venue=st.radio("Venue",VENUES,horizontal=True,key="btc_v2_venue")
    left=st.radio("Checkpoint remaining",(10,5,2),horizontal=True,key="btc_v2_left")
    minute=15-left
    history=sorted([r for r in rows if r["platform"]==venue and r["checkpoint"]==minute],
                   key=lambda r:r["observed_utc"])
    count=len({r["window_start_utc"] for r in history if eligible(r)})
    model=models.get(key(venue,minute))
    if model is None:
        st.info(f"Warmup: {count}/{MIN_WINDOWS} eligible settled windows. No trained V2 probability or paper signal yet.")
        st.progress(min(1.,count/MIN_WINDOWS))
    elif not model["enabled"]:
        st.warning(f"Frozen model disabled: {model['reason']}. No paper signal.")
    else:
        st.info("Frozen model passed its first unseen-window calibration/holdout check. Forward paper only.")
    # GitHub commit delays must not turn an old quote into a live signal.
    # While the page is open, an independent read-only preview can collect the
    # current checkpoint; no previews are added to paper results.
    current=now();window=floor_window(current);preview=None
    if current.minute%15==minute and current.second<25:
        candidate=history[-1] if history else None
        existing=bool(candidate and candidate["window_start_utc"]==window.isoformat()
                      and dt(candidate["observed_utc"])<=current
                      and (current-dt(candidate["observed_utc"])).total_seconds()<20)
        if not existing:
            prior=[r for r in rows if r["window_start_utc"]==window.isoformat() and r["checkpoint"]<minute]
            try:
                fresh_rows=live_preview(window.isoformat(),minute,models,prior)
                preview=next((r for r in fresh_rows if r["platform"]==venue),None)
            except (OSError,ValueError,TypeError,KeyError): pass
    if preview is None and not history:
        st.info("Waiting for first live checkpoint. Missed slots are never backfilled.")
    else:
        r=preview if preview is not None else history[-1]
        current=now(); observed=dt(r["observed_utc"])
        if preview is not None:
            st.caption("Live read-only preview; never written to the paper ledger. Scheduled captures alone count in results.")
        fresh=observed<=current<min(dt(r["target_utc"]),observed+timedelta(seconds=50))
        st.caption(f"Latest {observed:%b %d %H:%M:%S UTC} · {r['status']} · official expiry {dt(r['target_utc']):%H:%M UTC}")
        if not fresh:
            st.warning("Past checkpoint only. No current signal.")
        else:
            if r.get("probability") is not None:
                a,b=st.columns(2)
                a.metric("V2 P(UP)",pct(r["probability"]))
                b.metric("V2 P(DOWN)",pct(1-r["probability"]))
            if r.get("paper_side"):
                st.success(r["signal"]+" (hypothetical; no order)")
            else: st.info(r["signal"])
            if r.get("reversal"): st.warning(r["reversal"])
        if r.get("official_open") is not None:
            st.caption(f"Official opening threshold: ${r['official_open']:,.2f} · Coinbase {r.get('cb_direction') or 'unknown'} · Kraken {r.get('kr_direction') or 'unknown'}")
        a,b=st.columns(2)
        a.metric("V1 historical probability UP",pct(r.get("v1_probability")))
        b.metric("Market UP ask proxy",pct(r.get("market_probability")))
        st.caption("Baselines are not V2 predictions. Market proxy is normalized paired asks, not midpoint or guaranteed probability.")
        for side in ("UP","DOWN"):
            q=(r.get("quotes") or {}).get(side);cost=(r.get("costs") or {}).get(side)
            if q:
                st.write(f"{side}: observed ask {q['ask']*100:.1f}¢ · quoted depth {q['qty']:.1f}")
            if cost:
                st.caption(f"All-in modeled unit cost {cost['unit_cost']*100:.2f}¢ · {SHARES} shares · fee {dollars(cost['fee_total'])} ({cost['fee_source']}) · 1¢/share slippage stress")
            elif q: st.caption("No fill estimate: fee, depth or minimum-size check failed.")
        f=r.get("features")
        if f:
            st.write(f"Coinbase taker trade pressure {f['trade_pressure']:+.2f} · Coinbase book {f['cb_depth']:+.2f} · Kraken book {f['kr_depth']:+.2f}")
            st.caption(f"30m closed-bar volatility {f['volatility']:.3%}/min · latest bar lag {f['candle_age_min']:.0f}m · quote captured {f['quote_delay_sec']:.0f}s after checkpoint")
        if r.get("source_errors"):
            with st.expander("Missing data reasons"):
                st.write(r["source_errors"])
        if r.get("reversal") and not fresh:
            st.caption("Historical warning (not live): "+r["reversal"])
    if model and model.get("holdout"):
        st.markdown("#### Frozen holdout (before paper trading)")
        st.caption(f"Train {model['train']} · calibration {model['calibration']} · test {model['holdout_size']} distinct chronological windows")
        st.dataframe([dict(Model=name,**{k:round(v,4) if isinstance(v,float) else v for k,v in metric.items()})
            for name,metric in model["holdout"].items()],hide_index=True)
        st.caption("Lower Brier/log-loss is better. Frozen once; no holdout tuning.")
    st.markdown("#### Forward paper results")
    score=forward_results(rows,venue,minute)
    a,b,c=st.columns(3)
    a.metric("Unseen scored windows",score["windows"])
    b.metric("Paper fills (modeled)",score["paper"])
    c.metric("Modeled net",dollars(score["net"]))
    st.caption(f"Wins {score['wins']}/{score['paper']} · ROI {pct(score['roi'])} · {SHARES} shares/entry at observed ask + fee + slippage stress")
    if score.get("v2"):
        st.dataframe([dict(Model=name,**{k:round(v,4) if isinstance(v,float) else v for k,v in score[name].items()})
            for name in ("v2","lead","market")],hide_index=True)
    st.caption("Each venue/checkpoint is scored separately; horizons and venues overlap within the same BTC market window.")
    with st.expander("Recent checkpoint audit"):
        if history:
            st.dataframe([{"UTC":r["observed_utc"],"Status":r["status"],"Signal":r.get("signal"),
                           "P(UP)":pct(r.get("probability")),"Outcome":r.get("official_outcome"),
                           "Missing":", ".join(r.get("source_errors",{}))}
                           for r in reversed(history[-30:])],hide_index=True)
        else: st.write("No checkpoints yet.")
    st.caption("Public REST snapshots, not continuous exchange streams. No wallet, credentials, trading or automated orders.")
