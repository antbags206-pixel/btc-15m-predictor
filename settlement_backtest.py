"""Research-only BTC 15-minute market settlement and lead/volatility backtest.
GET-only public market data, no secrets, orders, or simulated profit claims.
"""
from __future__ import annotations
import argparse
import concurrent.futures as cf
import hashlib
import json
import math
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,urlopen

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

KALSHI="https://external-api.kalshi.com/trade-api/v2/markets"
POLY="https://gamma-api.polymarket.com/markets"
COINBASE="https://api.exchange.coinbase.com/products/BTC-USD/candles"


def fetch(url,params,cache,key):
    p=cache/f"{key}.json"
    if p.exists():
        return json.loads(p.read_text())
    u=url+"?"+urlencode(params,doseq=True)
    for n in range(5):
        try:
            with urlopen(Request(u,headers={"User-Agent":"BTC-Settlement-Research/1.0"}),timeout=35) as r:
                data=json.load(r)
            p.write_text(json.dumps(data,separators=(",",":")))
            return data
        except Exception:
            if n==4: raise
            time.sleep(2**n)


def get_kalshi(start,end,cache):
    out=[];cursor="";seen=set();i=0
    while True:
        q={"series_ticker":"KXBTC15M","status":"settled","min_settled_ts":int(start.timestamp()),
           "max_settled_ts":int(end.timestamp())+300,"limit":1000}
        if cursor:q["cursor"]=cursor
        data=fetch(KALSHI,q,cache,f"kalshi_{int(start.timestamp())}_{int(end.timestamp())}_{i}")
        if not isinstance(data,dict) or "markets" not in data: raise ValueError("Unexpected Kalshi response")
        out.extend(data["markets"]);i+=1
        cursor=data.get("cursor")
        print(f"Kalshi: {len(out)} markets read",flush=True)
        if not cursor:break
        if cursor in seen:raise RuntimeError("Repeated Kalshi page")
        seen.add(cursor)
    return out


def get_poly(start,end,cache):
    times=list(range(int(start.timestamp()),int(end.timestamp()),900))
    chunks=[times[i:i+50] for i in range(0,len(times),50)]
    def page(ts):
        return fetch(POLY,{"slug":[f"btc-updown-15m-{t}" for t in ts],"closed":"true","limit":100},cache,f"poly_{ts[0]}_{ts[-1]}")
    rows=[]
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        jobs=[pool.submit(page,t) for t in chunks]
        for i,f in enumerate(cf.as_completed(jobs),1):
            d=f.result()
            if not isinstance(d,list):raise ValueError("Unexpected Polymarket response")
            rows.extend(d)
            if i%10==0 or i==len(jobs):print(f"Polymarket: {i}/{len(jobs)} chunks",flush=True)
    return rows


def get_bars(start,end,cache):
    lo=int((start-pd.Timedelta(hours=2)).timestamp());hi=int(end.timestamp())
    times=[(a,min(a+299*300,hi)) for a in range(lo,hi,299*300)]
    def page(bounds):
        a,b=bounds
        d=fetch(COINBASE,{"granularity":300,"start":pd.Timestamp(a,unit="s",tz="UTC").isoformat(),
                         "end":pd.Timestamp(b,unit="s",tz="UTC").isoformat()},cache,f"cb5_{a}_{b}")
        if not isinstance(d,list):raise ValueError("Unexpected Coinbase response")
        return [r for r in d if len(r)==6 and a<=int(r[0])<b]
    rows=[]
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        jobs=[pool.submit(page,t) for t in times]
        for i,f in enumerate(cf.as_completed(jobs),1):
            rows.extend(f.result())
            if i%10==0 or i==len(jobs):print(f"Coinbase: {i}/{len(jobs)} chunks",flush=True)
    bars=pd.DataFrame(rows,columns=["start","low","high","open","close","volume"])
    bars=bars.drop_duplicates("start").set_index("start").sort_index().astype(float)
    bars.index=pd.to_datetime(bars.index,unit="s",utc=True)+pd.Timedelta(minutes=5)
    return bars.reindex(pd.date_range(pd.Timestamp(lo+300,unit="s",tz="UTC"),end,freq="5min"))


def kalshi_labels(rows,start,end):
    keep=[]
    for m in rows:
        try:
            t=pd.Timestamp(m["open_time"]);close=pd.Timestamp(m["close_time"])
            ref=float(m["floor_strike"]);final=float(m["expiration_value"])
            result=m["result"];rules=(m["rules_primary"]+" "+m["rules_secondary"]).lower()
            if not(start<=t<end and close==t+pd.Timedelta(minutes=15) and close<=end
                and t.minute%15==0 and t.second==0 and m["ticker"].startswith("KXBTC15M-")
                and result in ("yes","no") and m["status"] in ("finalized","settled")
                and m["strike_type"]=="greater_or_equal" and "brti" in rules and "sixty seconds" in rules
                and ref>0 and final>0 and math.isfinite(ref) and math.isfinite(final)
                and (result=="yes")== (final>=ref)):
                continue
            keep.append({"window":t,"id":m["ticker"],"platform":"Kalshi","official_open":ref,"official_close":final,"up":int(result=="yes")})
        except (KeyError,ValueError,TypeError):continue
    return pd.DataFrame(keep)


def poly_labels(rows,start,end):
    keep=[]
    for m in rows:
        try:
            slug=m["slug"];t=pd.Timestamp(m["eventStartTime"]);close=pd.Timestamp(m["endDate"])
            if slug!=f"btc-updown-15m-{int(t.timestamp())}" or not(start<=t<end and close==t+pd.Timedelta(minutes=15) and close<=end):continue
            rules=m["description"].lower()
            if not(m["closed"] and (m.get("resolutionStatus")=="resolved" or m.get("umaResolutionStatus")=="resolved")
                and "chainlink" in rules and "twap" in rules and "60-second" in rules):continue
            outcomes=json.loads(m["outcomes"]) if isinstance(m["outcomes"],str) else m["outcomes"]
            prices=json.loads(m["outcomePrices"]) if isinstance(m["outcomePrices"],str) else m["outcomePrices"]
            if len(prices)!=2 or set(outcomes)!={"Up","Down"}:continue
            pay={o:float(p) for o,p in zip(outcomes,prices)}
            if sorted(pay.values())!=[0,1]:continue
            meta=next(e["eventMetadata"] for e in m["events"] if e.get("slug")==slug)
            ref=float(meta["priceToBeat"]);final=float(meta["finalPrice"])
            up=int(pay["Up"]==1)
            if not(ref>0 and final>0 and math.isfinite(ref) and math.isfinite(final) and up==int(final>=ref)):continue
            keep.append({"window":t,"id":slug,"platform":"Polymarket","official_open":ref,"official_close":final,"up":up})
        except (KeyError,ValueError,TypeError,StopIteration):continue
    return pd.DataFrame(keep)


def collect_examples(labels,bars):
    # Candle time index is END, so return and volatility features at t use
    # only closed 5-minute candles. Official opening threshold is historical
    # metadata; its exact historical publication delay is not available.
    p=bars["close"];lp=np.log(p);ret=lp.diff()
    v30=ret.rolling(6,min_periods=6).std()
    v60=ret.rolling(12,min_periods=12).std()
    out=[]
    for row in labels.itertuples(index=False):
        try:
            cb_open=float(p.loc[row.window]);cb_final=float(p.loc[row.window+pd.Timedelta(minutes=15)])
            if not np.isfinite([cb_open,cb_final]).all() or min(cb_open,cb_final)<=0:continue
            for elapsed in (5,10):
                t=row.window+pd.Timedelta(minutes=elapsed);left=15-elapsed
                price=float(p.loc[t]);sigma30=float(v30.loc[t]);sigma60=float(v60.loc[t])
                if not np.isfinite([price,sigma30,sigma60]).all() or price<=0 or sigma30<=0 or sigma60<=0:continue
                lead=math.log(price/row.official_open)
                cb_lead=math.log(price/cb_open)
                norm=lead/(sigma30*math.sqrt(left/5))
                out.append({"window":row.window,"decision":t,"market_id":row.id,"platform":row.platform,
                            "left":left,"lead":lead,"cb_lead":cb_lead,"vol30":sigma30,"vol60":sigma60,
                            "norm_lead":norm,"up":row.up,"leader":int(lead>=0),
                            "cb_label":int(cb_final>=cb_open)})
        except KeyError:continue
    return pd.DataFrame(out)


def metrics(f,pred):
    y=f["up"].to_numpy();pred=np.clip(np.asarray(pred),1e-6,1-1e-6)
    return {"n":len(y),"accuracy":float(((pred>=.5)==y).mean()),"brier":float(np.mean((pred-y)**2)),
            "log_loss":float(-np.mean(y*np.log(pred)+(1-y)*np.log(1-pred)))}


def evaluate(examples,start,end):
    # Split by entire UTC window, never by repeated observations.
    cutoff1=start+(end-start)/2;cutoff2=start+(end-start)*.75
    result={}
    for platform,group in examples.groupby("platform"):
        platform_result={}
        for left,g in group.groupby("left"):
            train=g[g.window<cutoff1];val=g[(g.window>=cutoff1)&(g.window<cutoff2)];test=g[g.window>=cutoff2]
            if min(len(train),len(val),len(test))<100 or train.up.nunique()!=2:
                platform_result[str(left)]={"insufficient_data":{"train":len(train),"validation":len(val),"test":len(test)}};continue
            prior=float(train.up.mean())
            def score_set(f, models):
                output={"training_prior":metrics(f,np.full(len(f),prior)),
                        "hard_leader":metrics(f, np.where(f.leader.to_numpy()==1,1.,0.))}
                for name,model,cols in models:output[name]=metrics(f,model.predict_proba(f[cols])[:,1])
                return output
            models=[]
            variants={"lead_only":["lead"],"coinbase_proxy_lead":["cb_lead"],"lead_normalized_by_volatility":["norm_lead"],
                      "lead_and_volatility":["lead","vol30","vol60","norm_lead"]}
            for name,cols in variants.items():
                model=make_pipeline(StandardScaler(),LogisticRegression(C=1.0,max_iter=1000))
                model.fit(train[cols],train.up)
                models.append((name,model,cols))
            val_metrics=score_set(val,models);test_metrics=score_set(test,models)
            chosen=min(variants,key=lambda n:val_metrics[n]["brier"])
            platform_result[str(left)]={"split":{"train":len(train),"validation":len(val),"holdout":len(test)},
                "selected_validation_brier":chosen,"validation":val_metrics,"holdout":test_metrics,
                "coinbase_outcome_agreement":float((test.cb_label==test.up).mean()),
                "note":"Hard leader is an accuracy baseline; extreme probability scores are not calibrated. No market quotes/fees or payout test."}
        result[platform]=platform_result
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",required=True);parser.add_argument("--end",required=True)
    parser.add_argument("--cache",type=Path,default=Path(".settlement_cache"))
    parser.add_argument("--output",type=Path,default=Path("settlement_backtest_results.json"))
    a=parser.parse_args();start,end=pd.to_datetime(a.start,utc=True),pd.to_datetime(a.end,utc=True)
    if start>=end or end>pd.Timestamp.now(tz="UTC").floor("min") or start.minute or end.minute:
        raise ValueError("Choose completed historical hour-aligned UTC dates.")
    a.cache.mkdir(parents=True,exist_ok=True)
    # Independent providers; keep individual request counts modest.
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        k=pool.submit(get_kalshi,start,end,a.cache);p=pool.submit(get_poly,start,end,a.cache);b=pool.submit(get_bars,start,end,a.cache)
        kr,pr,bars=k.result(),p.result(),b.result()
    kl=kalshi_labels(kr,start,end);pl=poly_labels(pr,start,end)
    if kl.empty or pl.empty:raise ValueError("No validated labels for at least one platform")
    labels=pd.concat([kl,pl],ignore_index=True).drop_duplicates(["platform","id"])
    if labels.duplicated(["platform","window"]).any():raise ValueError("Conflicting platform windows")
    examples=collect_examples(labels,bars)
    paired=kl.merge(pl,on="window",suffixes=("_kalshi","_poly"))
    result={"dataset":{"start":start.isoformat(),"end":end.isoformat(),"coinbase_5m_expected":len(bars),
             "coinbase_5m_present":int(bars.notna().all(axis=1).sum()),"kalshi_raw":len(kr),"poly_raw":len(pr),
             "validated_labels":labels.groupby("platform").size().to_dict(),"paired_windows":len(paired),
             "paired_direction_agreement":float((paired.up_kalshi==paired.up_poly).mean()) if len(paired) else None,
             "examples":len(examples),"model_input_notice":"Coinbase closed 5m candles, platform opening/final threshold from public resolved market metadata. Historical publication time of opening threshold not verified; never use outcome or post-cutoff data as feature. No market prices or P&L.",
             "examples_sha256":hashlib.sha256(examples.sort_values(["platform","window","left"]).to_csv(index=False).encode()).hexdigest()},
             "results":evaluate(examples,start,end)}
    a.output.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result,indent=2))

if __name__=="__main__":main()
