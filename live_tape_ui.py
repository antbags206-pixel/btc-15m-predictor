"""Independent, read-only dashboard tape. Auto-refreshes only when opened."""
import streamlit as st
from datetime import timedelta
from platform_settlement_collector import now,dt,floor_window
from live_tape import (panel_snapshot,tape_fresh,candles10,final_minute,required_remaining_mean,
                       large_matches,new_alert_ids,LOOKBACK)

@st.cache_data(ttl=8,show_spinner=False)
def read_panel(window_iso):
    return panel_snapshot(dt(window_iso))

def money(x):
    return f"${x:,.2f}"

def chart_spec(candles,reference=None):
    x={"field":"start","type":"temporal","title":"UTC","scale":{"type":"utc"},"axis":{"format":"%H:%M:%S","labelOverlap":True}}
    tooltip=[{"field":"start","type":"temporal","title":"UTC start"},
             *[{"field":k,"type":"quantitative","format":",.2f","title":k.title()} for k in ("open","high","low","close")],
             {"field":"volume","type":"quantitative","format":".4f","title":"BTC volume"},
             {"field":"count","type":"quantitative","title":"Matches"},
             {"field":"complete","type":"nominal","title":"Complete"}]
    color={"field":"direction","type":"nominal","scale":{"domain":["UP","DOWN"],"range":["#199B72","#D85A62"]},"legend":None}
    opacity={"condition":{"test":"datum.complete","value":1},"value":.45}
    common={"x":x,"color":color,"opacity":opacity,"tooltip":tooltip}
    yl={"scale":{"zero":False},"type":"quantitative","title":"BTC/USD (Coinbase)"}
    spec={"$schema":"https://vega.github.io/schema/vega-lite/v5.json",
          "height":285,"data":{"values":candles},"layer":[
        {"mark":{"type":"rule","strokeWidth":1.5},"encoding":{**common,"y":{"field":"low",**yl},"y2":{"field":"high"}}},
        {"mark":{"type":"bar","size":10,"strokeWidth":1},"encoding":{**common,"y":{"field":"open",**yl},"y2":{"field":"close"}}}
    ]}
    if reference is not None:
        spec["layer"].append({"data":{"values":[{"reference":reference}]},"mark":{"type":"rule","color":"#D5A333","strokeWidth":2,"strokeDash":[5,3]},
                              "encoding":{"y":{"field":"reference",**yl},"tooltip":[{"field":"reference","type":"quantitative","format":",.2f","title":"Official opening threshold"}]}})
    return spec

def ref_for(refs,venue,window,current):
    r=refs.get(venue)
    if not r or r.get("window")!=window.isoformat():return None
    try:
        if not 0<=(current-dt(r["observed"])).total_seconds()<=20:return None
    except (ValueError,TypeError,KeyError):return None
    return r

@st.fragment(run_every="10s")
def render_live_tape():
    st.subheader("Live BTC tape · 10-second candles")
    st.caption("Public Coinbase BTC/USD matches · read-only research · no orders")
    venue=st.radio("Compare to opening threshold",("Kalshi","Polymarket"),horizontal=True,key="live_tape_venue")
    start=now();window=floor_window(start);target=window+timedelta(minutes=15)
    try:
        panel=read_panel(window.isoformat())
    except (ValueError,TypeError,OSError,KeyError) as exc:
        st.warning(f"Public tape unavailable: {exc}. No live indicator or alerts.")
        return
    current=now()
    if floor_window(current)!=window or panel.get("window")!=window.isoformat():
        st.info("A new 15-minute round started. Waiting for fresh round data.")
        return
    left=max(0,int((target-current).total_seconds()))
    st.metric("Time to 15-minute expiry",f"{left//60}:{left%60:02d}")
    ref=ref_for(panel["refs"],venue,window,current)
    tape=panel.get("tape")
    if not tape or not tape_fresh(tape,current):
        st.warning("Coinbase trade data unavailable or stale. Withholding price, proxy average and large-match alerts.")
        if ref:
            st.metric(f"{venue} official opening threshold",money(ref["reference"]))
        if panel["errors"]:
            with st.expander("Unavailable sources"):st.write(panel["errors"])
        return
    latest=tape["trades"][-1];price=latest["price"]
    c1,c2=st.columns(2)
    c1.metric("Coinbase last matched price",money(price))
    if ref:
        refprice=ref["reference"]
        c2.metric(f"{venue} official opening threshold",money(refprice))
        st.caption(f"Coinbase match is {abs(price-refprice):,.2f} USD {'above' if price>refprice else 'below' if price<refprice else 'at'} the threshold. "
                   "This is not the venue's settlement index.")
    else:
        refprice=None;c2.metric(f"{venue} official opening threshold","Unavailable")
        st.info("Current venue threshold could not be verified. No gap displayed.")
    other="Polymarket" if venue=="Kalshi" else "Kalshi"
    otherref=ref_for(panel["refs"],other,window,current)
    if otherref:
        st.caption(f"{other} official opening threshold: {money(otherref['reference'])} (separate contract).")
    age=(current-dt(tape["latest"])).total_seconds()
    st.caption(f"Last actual match {dt(tape['latest']):%H:%M:%S} UTC · {age:.1f}s old · {tape['pages']} public page(s)")
    if tape.get("warning"):
        st.caption(tape["warning"]+". Only the newest uninterrupted observed span is used.")
    bars=candles10(tape,current)
    if bars:
        st.vega_lite_chart(spec=chart_spec(bars,refprice),width="stretch")
        st.caption(f"{sum(b['complete'] for b in bars)} completed candles · faint current bar is partial. "
                   f"At most {LOOKBACK//60} minutes of contiguous recent data; missing buckets omitted, not fabricated.")
        with st.expander("Latest candle values"):
            st.dataframe([{"UTC":dt(b["start"]).strftime("%H:%M:%S"),"Open":round(b["open"],2),"High":round(b["high"],2),
                           "Low":round(b["low"],2),"Close":round(b["close"],2),"BTC":round(b["volume"],4),
                           "Matches":b["count"],"Status":"Closed" if b["complete"] else "Partial"} for b in reversed(bars)],hide_index=True)
    else:
        st.info("Waiting for an uninterrupted, fully bracketed 10-second candle. No synthetic bars.")
    st.markdown("#### Final-minute average · Coinbase proxy")
    st.caption("Not official settlement data. The validated Kalshi rule uses CF Benchmarks BRTI; the validated Polymarket rule uses Chainlink 60-second TWAP. Unrecognized rules are withheld. "
               "Neither official live oracle is computed or imitated here.")
    if ref:st.caption("Selected venue rule: "+ref["rule"]+".")
    proxy=final_minute(tape,target,current)
    if proxy["wall_elapsed"]==0:
        until=max(0,int((target-timedelta(seconds=60)-current).total_seconds()))
        st.info(f"Final-minute sampling starts in {until//60}:{until%60:02d}.")
    else:
        st.caption(f"Observed complete-second closes: {proxy['covered']}/{proxy['expected']} available seconds · "
                   f"{proxy['wall_elapsed']}/60 wall-clock seconds elapsed.")
        if proxy["average"] is None:
            st.warning(proxy["reason"]+". No average estimate.")
        else:
            avg=proxy["average"]
            st.metric("Observed Coinbase proxy mean",money(avg),
                      f"{avg-refprice:+,.2f} vs opening threshold" if refprice is not None else None,delta_color="off")
            st.caption(f"Equal-weight actual trade close per observed second through {dt(proxy['end']):%H:%M:%S} UTC. "
                       "No interpolation, extrapolation or prediction.")
            if refprice is not None:
                needed=required_remaining_mean(proxy,refprice)
                if needed is not None:
                    st.write(f"**Arithmetic context only:** the remaining Coinbase seconds would need to average {money(needed)} "
                             f"for the full 60-second *proxy* mean to equal the selected threshold.")
    if (current-window).total_seconds()<75:
        previous=final_minute(tape,window,current)
        if previous.get("complete") and previous.get("average") is not None:
            st.caption(f"Previous round's fully observed Coinbase proxy mean: {money(previous['average'])} "
                       f"(ended {window:%H:%M} UTC; not official settlement).")
    st.markdown("#### Large observed matches")
    st.caption("One Coinbase match, not a trader/whale identity or an aggregated order. "
               "Flags the largest recent matches against the preceding 60-second size distribution; "
               "requires >=100 prior matches. Threshold = max($25k, prior p99, 8× prior median).")
    alerts,status=large_matches(tape,current)
    st.caption(status+". Direction is taker side (maker side reversed); follow-through is unknown.")
    if alerts:
        new,seen=new_alert_ids(alerts,st.session_state.get("live_tape_seen",[]),current)
        st.session_state["live_tape_seen"]=seen
        for a in new:
            st.toast(f"Large Coinbase taker {a['taker']}: {money(a['notional'])}",icon="📊")
        st.dataframe([{"UTC":dt(a["time"]).strftime("%H:%M:%S"),"Taker":a["taker"],
                       "Notional":money(a["notional"]),"BTC":round(a["size"],5),"Threshold":money(a["threshold"]),
                       "Prior matches":a["baseline_count"]} for a in alerts],hide_index=True)
    elif "applied" in status:
        st.info("No qualifying large match in the recent observed tape.")
    if panel["errors"]:
        with st.expander("Unavailable sources"):st.write(panel["errors"])
    st.caption("Refreshes approximately every 10 seconds while this tab is open. No push alerts or background collection, "
               "no paper entries, no change to V2 model/history. These observations do not establish a trading edge.")
