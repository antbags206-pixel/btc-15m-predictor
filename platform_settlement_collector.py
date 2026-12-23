"""Public GET-only settlement research. No orders, credentials, or market odds.
Records official references before expiry, Coinbase spot/closed-bar volatility,
and official outcomes later. Does not change either existing prediction ledger.
"""
import csv
import json
import math
import os
import statistics
from datetime import datetime,timedelta,timezone
from urllib.parse import urlencode,quote
from urllib.request import Request,urlopen

KALSHI="https://external-api.kalshi.com/trade-api/v2/markets"
POLY="https://gamma-api.polymarket.com/events/slug/"
CB="https://api.exchange.coinbase.com/products/BTC-USD/candles"
SPOT="https://api.coinbase.com/v2/prices/BTC-USD/spot"
FILE="platform_settlement_research.csv"
FIELDS=["platform","market_id","window_start_utc","target_utc","reference_observed_utc",
        "official_open","observed_utc","coinbase_spot","minutes_left","closed_bar_utc",
        "volatility_30m","volatility_60m","log_lead","normalized_lead","leader_direction",
        "official_final","official_outcome","leader_correct","checked_utc","status"]

def now():return datetime.now(timezone.utc)
def floor_window(t):return t.replace(minute=t.minute//15*15,second=0,microsecond=0)
def dt(s):return datetime.fromisoformat(s.replace("Z","+00:00"))
def get(url,params=None):
    if params:url+="?"+urlencode(params,doseq=True)
    with urlopen(Request(url,headers={"User-Agent":"BTC-Settlement-Research/1.0"}),timeout=20) as r:return json.load(r)
def positive(v):
    v=float(v)
    if v<=0 or not math.isfinite(v):raise ValueError("Missing/invalid price")
    return v
def kalshi_reference(m,window):
    rules=(m.get("rules_primary","")+" "+m.get("rules_secondary","")).lower()
    if not(m["ticker"].startswith("KXBTC15M-") and dt(m["open_time"])==window
        and dt(m["close_time"])==window+timedelta(minutes=15)
        and m["strike_type"]=="greater_or_equal" and "brti" in rules and "sixty seconds" in rules):
        raise ValueError("Unexpected Kalshi market definition")
    return {"id":m["ticker"],"ref":positive(m["floor_strike"])}
def poly_reference(event,window):
    slug=f"btc-updown-15m-{int(window.timestamp())}"
    market=next(m for m in event["markets"] if m["slug"]==slug)
    rules=market["description"].lower()
    if not(event["slug"]==slug and dt(market["eventStartTime"])==window
        and dt(market["endDate"])==window+timedelta(minutes=15)
        and "chainlink" in rules and "twap" in rules and "60-second" in rules):
        raise ValueError("Unexpected Polymarket market definition")
    return {"id":slug,"ref":positive(event["eventMetadata"]["priceToBeat"]),"market":market}
def get_open_markets(window,getter=get,clock=now):
    refs={}
    try:
        response=getter(KALSHI,{"series_ticker":"KXBTC15M","status":"open","limit":100})
        for m in response["markets"]:
            if dt(m["open_time"])==window and m["status"]=="active" and not m["result"]:
                refs["Kalshi"]={**kalshi_reference(m,window),"checked":clock()}
                break
    except (OSError,ValueError,KeyError,TypeError,StopIteration) as e:print(f"::warning::Kalshi reference unavailable: {e}")
    try:
        event=getter(POLY+f"btc-updown-15m-{int(window.timestamp())}")
        ref=poly_reference(event,window)
        if not ref["market"]["closed"]:refs["Polymarket"]={**ref,"checked":clock()}
    except (OSError,ValueError,KeyError,TypeError,StopIteration) as e:print(f"::warning::Polymarket reference unavailable: {e}")
    return refs

def create_observations(rows,getter=get,clock=now):
    before=clock();window=floor_window(before);target=window+timedelta(minutes=15)
    if {r["platform"] for r in rows if r["window_start_utc"]==window.isoformat()}=={"Kalshi","Polymarket"}:return 0
    if target-before<timedelta(minutes=1):return 0
    refs=get_open_markets(window,getter,clock)
    if not refs:return 0
    start=before-timedelta(minutes=75)
    raw=getter(CB,{"granularity":300,"start":start.isoformat(),"end":before.isoformat()})
    spot=positive(getter(SPOT)["data"]["amount"]);obs=clock()
    if floor_window(obs)!=window or target-obs<timedelta(minutes=1):return 0
    # Last completely closed 5-minute candle, 13 contiguous closes.
    last=int(obs.timestamp())//300*300-300
    by_ts={int(c[0]):positive(c[4]) for c in raw if len(c)>=5 and int(c[0])+300<=obs.timestamp()}
    times=[last-300*i for i in reversed(range(13))]
    if any(t not in by_ts for t in times):return 0
    returns=[math.log(by_ts[b]/by_ts[a]) for a,b in zip(times,times[1:])]
    v30=statistics.stdev(returns[-6:]);v60=statistics.stdev(returns)
    if not math.isfinite(v30) or v30<=0 or not math.isfinite(v60) or v60<=0:return 0
    mins=(target-obs).total_seconds()/60;added=0
    for platform,ref in refs.items():
        if any(r["platform"]==platform and r["window_start_utc"]==window.isoformat() for r in rows):continue
        # Do not backfill reference data acquired after decision/expiry.
        if not window<=ref["checked"]<=obs<target:continue
        lead=math.log(spot/ref["ref"]);norm=lead/(v30*math.sqrt(mins/5))
        rows.append({**dict.fromkeys(FIELDS,""),"platform":platform,"market_id":ref["id"],
                     "window_start_utc":window.isoformat(),"target_utc":target.isoformat(),
                     "reference_observed_utc":ref["checked"].isoformat(),"official_open":repr(ref["ref"]),
                     "observed_utc":obs.isoformat(),"coinbase_spot":repr(spot),"minutes_left":repr(mins),
                     "closed_bar_utc":datetime.fromtimestamp(last+300,tz=timezone.utc).isoformat(),
                     "volatility_30m":repr(v30),"volatility_60m":repr(v60),"log_lead":repr(lead),
                     "normalized_lead":repr(norm),"leader_direction":"UP" if lead>=0 else "DOWN","status":"pending"});added+=1
    return added

def settle_observations(rows,getter=get,clock=now):
    count=0
    for row in rows:
        if row["status"]!="pending" or clock()<dt(row["target_utc"])+timedelta(minutes=1):continue
        window=dt(row["window_start_utc"])
        try:
            if row["platform"]=="Kalshi":
                m=getter(KALSHI+"/"+quote(row["market_id"],safe=""))["market"]
                ref=kalshi_reference(m,window)
                if m["status"] not in ("finalized","settled") or m["result"] not in ("yes","no"):continue
                official=positive(m["expiration_value"]);answer="UP" if m["result"]=="yes" else "DOWN"
            elif row["platform"]=="Polymarket":
                e=getter(POLY+quote(row["market_id"],safe=""));ref=poly_reference(e,window);m=ref["market"]
                if not(m["closed"] and (m.get("resolutionStatus")=="resolved" or m.get("umaResolutionStatus")=="resolved")):continue
                sides=json.loads(m["outcomes"]) if isinstance(m["outcomes"],str) else m["outcomes"]
                pay=json.loads(m["outcomePrices"]) if isinstance(m["outcomePrices"],str) else m["outcomePrices"]
                if set(sides)!={"Up","Down"} or sorted(float(p) for p in pay)!=[0,1]:continue
                answer="UP" if float(pay[sides.index("Up")])==1 else "DOWN"
                official=positive(e["eventMetadata"]["finalPrice"])
            else:continue
            # If official opening reference was revised, keep row visible but
            # exclude it from scores rather than changing saved input.
            if not math.isclose(ref["ref"],float(row["official_open"]),rel_tol=0,abs_tol=1e-8):
                row.update(status="reference_revised",official_final=repr(official),official_outcome=answer,
                           checked_utc=clock().isoformat());continue
            if answer!=("UP" if official>=ref["ref"] else "DOWN"):continue
            row.update(official_final=repr(official),official_outcome=answer,
                       leader_correct=str(answer==row["leader_direction"]),checked_utc=clock().isoformat(),status="completed")
            count+=1
        except (OSError,ValueError,KeyError,TypeError,StopIteration) as e:print(f"::warning::Settlement unavailable ({row['platform']}): {e}")
    return count

def main():
    rows=[]
    if os.path.exists(FILE):
        with open(FILE,newline="") as f:
            reader=csv.DictReader(f)
            if reader.fieldnames!=FIELDS:raise ValueError("Unexpected settlement ledger schema")
            rows=list(reader)
    added=0
    try:added=create_observations(rows)
    except (OSError,ValueError,KeyError,TypeError,StopIteration) as e:print(f"::warning::Live settlement observation unavailable: {e}")
    settled=settle_observations(rows)
    with open(FILE+".tmp","w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=FIELDS);w.writeheader();w.writerows(rows)
    os.replace(FILE+".tmp",FILE)
    print(f"Platform research observations: created={added}, settled={settled}, records={len(rows)}")

if __name__=="__main__":main()
