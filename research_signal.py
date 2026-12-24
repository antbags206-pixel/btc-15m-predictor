"""Read-only dashboard research signals; never places or schedules trades."""
import json
import math
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,urlopen
from platform_settlement_collector import KALSHI,POLY,kalshi_reference,poly_reference,floor_window

BOOK="https://clob.polymarket.com/book"
MODEL_PATH=Path(__file__).with_name("signal_model.json")

def utcnow():return datetime.now(timezone.utc)
def get_json(url,params=None):
    if params:url+="?"+urlencode(params,doseq=True)
    with urlopen(Request(url,headers={"User-Agent":"BTC-Dashboard-Research"}),timeout=6) as r:return json.load(r)
def ask_price(value,size=None):
    try:
        p=float(value)
        if not math.isfinite(p) or not 0<p<=1 or (size is not None and float(size)<=0):return None
        return p
    except (TypeError,ValueError):return None
def parse_array(x):return json.loads(x) if isinstance(x,str) else x

def book_ask(data,token,condition,now):
    if str(data.get("asset_id"))!=str(token) or data.get("market")!=condition:return None
    try:
        stamp=float(data["timestamp"])/1000
        age=now.timestamp()-stamp
        if not -5<=age<=45:return None
    except (KeyError,TypeError,ValueError):return None
    prices=[ask_price(x.get("price"),x.get("size")) for x in data.get("asks",[])]
    return min((p for p in prices if p is not None),default=None)

def market_snapshot(platform,window,getter=get_json,clock=utcnow):
    started=clock()
    if floor_window(started)!=window:raise ValueError("Window changed; retry")
    if platform=="Kalshi":
        d=getter(KALSHI,{"series_ticker":"KXBTC15M","status":"open","limit":100})
        m=next((m for m in d["markets"] if datetime.fromisoformat(m["open_time"].replace("Z","+00:00"))==window and m["status"]=="active" and not m["result"]),None)
        if m is None:raise ValueError("Active Kalshi window unavailable")
        detail=kalshi_reference(m,window)
        asks={"UP":ask_price(m.get("yes_ask_dollars"),m.get("yes_ask_size_fp")),
              "DOWN":ask_price(m.get("no_ask_dollars"),m.get("no_ask_size_fp"))}
    elif platform=="Polymarket":
        slug=f"btc-updown-15m-{int(window.timestamp())}"
        e=getter(POLY+slug);detail=poly_reference(e,window);m=detail["market"]
        if m["closed"] or m.get("acceptingOrders") is False:raise ValueError("Active Polymarket window unavailable")
        labels=parse_array(m["outcomes"]);tokens=parse_array(m.get("clobTokenIds") or m.get("positionIds"))
        if set(labels)!={"Up","Down"} or len(tokens)!=2:raise ValueError("Unexpected market outcomes")
        ids={x.upper():str(y) for x,y in zip(labels,tokens)}
        def one(k):
            try:
                b=getter(BOOK,{"token_id":ids[k]})
                return k,book_ask(b,ids[k],m["conditionId"],clock())
            except (OSError,KeyError,ValueError,TypeError):return k,None
        with ThreadPoolExecutor(max_workers=2) as pool:asks=dict(pool.map(one,("UP","DOWN")))
    else:raise ValueError("Unknown platform")
    observed=clock()
    if floor_window(observed)!=window or (observed-started).total_seconds()>15:
        raise ValueError("Market snapshot stale or crossed boundary")
    return {"market_id":detail["id"],"window":window.isoformat(),"reference":detail["ref"],
            "quote_at":observed.isoformat(),"asks":asks}

def features(candles,reference,window,now):
    # Use exactly the most recently CLOSED minute. If absent, show no signal.
    last_end=int(now.timestamp())//60*60
    last_start=last_end-60
    elapsed=(last_end-int(window.timestamp()))//60
    left=15-elapsed
    if not 1<=left<=14:raise ValueError("Waiting for the first completed minute")
    by_ts={}
    for c in candles:
        if len(c)<5:continue
        ts=int(c[0]);p=float(c[4])
        if ts+60<=now.timestamp() and math.isfinite(p) and p>0:by_ts[ts]=p
    times=[last_start-i*60 for i in reversed(range(31))]
    if any(t not in by_ts for t in times):raise ValueError("Latest closed minute history unavailable")
    p=by_ts[last_start];returns=[math.log(by_ts[b]/by_ts[a]) for a,b in zip(times,times[1:])]
    vol=statistics.stdev(returns)
    if vol<=0 or not math.isfinite(vol) or not math.isfinite(reference) or reference<=0:raise ValueError("Invalid volatility/reference")
    lead=math.log(p/reference)
    return {"lead":lead,"normalized_lead":lead/(vol*math.sqrt(left)),"minutes_left":left,
            "vol30":vol,"momentum5":math.log(p/by_ts[last_start-300]),
            "closed_price":p,"closed_at":datetime.fromtimestamp(last_end,tz=timezone.utc).isoformat()}

def probability(model,f):
    cols=model["features"]
    for k,(lo,hi) in model.get("feature_ranges",{}).items():
        if not lo <= f[k] <= hi:raise ValueError("Inputs outside historical training range")
    z=model["intercept"]+sum(w*(f[k]-c)/s for k,w,c,s in zip(cols,model["weights"],model["center"],model["scale"]))
    if not math.isfinite(z):raise ValueError("Invalid model output")
    # Stable logistic, sourced from the historical training coefficients.
    return min(.99,max(.01,1/(1+math.exp(-max(-50,min(50,z))))))

def evaluate_signal(p_up,asks,min_probability,min_gap,spot,ref):
    probs={"UP":p_up,"DOWN":1-p_up}
    if not (0<=p_up<=1 and math.isfinite(spot) and spot>0 and ref>0):raise ValueError("Invalid forecast")
    leader="UP" if spot>ref else "DOWN" if spot<ref else "TIED"
    candidates=[]
    gaps={}
    for side,p in probs.items():
        ask=asks.get(side);gap=p-ask if ask is not None else None
        gaps[side]=gap
        if side==leader and gap is not None and p>=min_probability and gap>=min_gap:candidates.append((gap,side))
    watch=max(candidates)[1] if candidates else None
    return {"probabilities":probs,"gaps":gaps,"leader":leader,"watch":watch}

def transition(previous,window_id,current,now):
    if not previous or previous.get("window_id")!=window_id:
        return {"window_id":window_id,"watch":current["watch"],"last_event":None,"event_at":None,"last_condition":None},None
    state=previous.copy();anchor=state.get("watch");event=None
    if anchor:
        if current["leader"] == "TIED":
            condition="TIED"
            message="Coinbase is at the opening reference. Neither side leads."
        elif current["leader"]!=anchor:
            condition="REVERSAL"
            message=f"Possible reversal: {anchor} → {current['leader']}. Coinbase crossed the opening reference."
        elif current["watch"]!=anchor:
            condition="WEAKENING"
            message=f"Signal weakened: {anchor} no longer meets the paper filter."
        else:
            condition=None;message=None
        if condition and condition!=state.get("last_condition"):
            event=message;state["last_event"]=message;state["event_at"]=now.isoformat()
        if condition is None:
            state["last_event"]=state["event_at"]=None
        state["last_condition"]=condition
    if current["watch"] and current["watch"]!=anchor:
        state["watch"]=current["watch"];state["last_condition"]=None
    return state,event

def load_model(platform,path=MODEL_PATH):
    data=json.loads(path.read_text())
    if data.get("version")!=1:raise ValueError("Unsupported research model")
    m=data["models"][platform]
    if min(m["train_windows"],m["validation_windows"],m["holdout"]["windows"])<100:raise ValueError("Insufficient historical windows")
    return m
