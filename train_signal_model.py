"""Fit read-only, research-only probability estimates from public settlements.
Use minute-close inputs as available at each decision, split entire market windows
chronologically, export simple logistic coefficients (no sklearn needed on app).
"""
import argparse,concurrent.futures as cf,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from settlement_backtest import get_kalshi,get_poly,kalshi_labels,poly_labels,fetch,COINBASE,metrics

FEATURES=["lead","normalized_lead","minutes_left","vol30","momentum5"]
VARIANTS={"normalized_time":["normalized_lead","minutes_left"],"lead_volatility":FEATURES}

def get_minutes(start,end,cache):
    lo=int((start-pd.Timedelta(hours=2)).timestamp());hi=int(end.timestamp())
    bounds=[(a,min(a+299*60,hi)) for a in range(lo,hi,299*60)]
    def page(b):
        a,z=b
        d=fetch(COINBASE,{"granularity":60,"start":pd.Timestamp(a,unit="s",tz="UTC").isoformat(),
                 "end":pd.Timestamp(z,unit="s",tz="UTC").isoformat()},cache,f"cb1_{a}_{z}")
        if not isinstance(d,list):raise ValueError("Unexpected Coinbase response")
        return [r for r in d if len(r)==6 and a<=int(r[0])<z]
    rows=[]
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        jobs=[pool.submit(page,b) for b in bounds]
        for i,f in enumerate(cf.as_completed(jobs),1):
            rows.extend(f.result())
            if i%20==0 or i==len(jobs):print(f"Minute data: {i}/{len(jobs)} chunks",flush=True)
    bars=pd.DataFrame(rows,columns=["ts","low","high","open","close","volume"])
    bars=bars.drop_duplicates("ts").set_index("ts").sort_index().astype(float)
    bars.index=pd.to_datetime(bars.index,unit="s",utc=True)+pd.Timedelta(minutes=1)
    return bars.reindex(pd.date_range(pd.Timestamp(lo+60,unit="s",tz="UTC"),end,freq="min"))

def examples(labels,bars):
    p=bars.close.where(bars.close>0);lp=np.log(p);ret=lp.diff()
    features=pd.DataFrame({"price":p,"vol30":ret.rolling(30).std(),"momentum5":lp-lp.shift(5)})
    d=[]
    for row in labels.itertuples():
        for elapsed in range(1,15):
            t=row.window+pd.Timedelta(minutes=elapsed);left=15-elapsed
            if t not in features.index:continue
            q=features.loc[t]
            if not np.isfinite(q).all() or q.vol30<=0:continue
            lead=math.log(q.price/row.official_open)
            d.append({"window":row.window,"decision":t,"platform":row.platform,"up":row.up,
                      "lead":lead,"normalized_lead":lead/(q.vol30*math.sqrt(left)),
                      "minutes_left":left,"vol30":q.vol30,"momentum5":q.momentum5})
    return pd.DataFrame(d)

def model_report(f,prob):
    s=metrics(f,prob)
    high=np.abs(prob-.5)>=.2
    s["high_probability_coverage"]=float(high.mean())
    s["high_probability_accuracy"]=float(((prob[high]>=.5)==f.up.to_numpy()[high]).mean()) if high.any() else None
    s["windows"]=int(f.window.nunique())
    s["calibration_bins"]=[]
    for lower in np.arange(0,1,.1):
        in_bin=(prob>=lower)&(prob<lower+.1)
        if in_bin.any():s["calibration_bins"].append({"probability_mean":float(prob[in_bin].mean()),"observed_up_rate":float(f.up.to_numpy()[in_bin].mean()),"n":int(in_bin.sum())})
    return s

def fit_models(rows,start,end):
    c1=start+(end-start)*.5;c2=start+(end-start)*.75
    output={}
    for platform,g in rows.groupby("platform"):
        train=g[g.window<c1];val=g[(g.window>=c1)&(g.window<c2)];test=g[g.window>=c2]
        if min(len(train),len(val),len(test))<300 or min(train.window.nunique(),val.window.nunique(),test.window.nunique())<100:
            raise ValueError(f"Insufficient independent windows for {platform}")
        models={}
        for name,cols in VARIANTS.items():
            m=make_pipeline(StandardScaler(),LogisticRegression(C=.1,max_iter=1000))
            m.fit(train[cols],train.up)
            v=metrics(val,np.clip(m.predict_proba(val[cols])[:,1],.01,.99))
            models[name]=(m,cols,v)
        chosen=min(models,key=lambda k:models[k][2]["brier"])
        m,cols,score=models[chosen]
        scaler=m[0];reg=m[1]
        prob=np.clip(m.predict_proba(test[cols])[:,1],.01,.99)
        holdout=model_report(test,prob)
        holdout["leader_accuracy"]=float(((test.lead>=0)==test.up).mean())
        by_time={}
        for left in (13,10,5,2):
            sub=test[test.minutes_left==left];s=model_report(sub,np.clip(m.predict_proba(sub[cols])[:,1],.01,.99));s["leader_accuracy"]=float(((sub.lead>=0)==sub.up).mean());by_time[str(left)]=s
        output[platform]={"model":chosen,"features":cols,"center":scaler.mean_.tolist(),"scale":scaler.scale_.tolist(),
                          "weights":reg.coef_[0].tolist(),"intercept":float(reg.intercept_[0]),
                          "feature_ranges":{c:[float(train[c].quantile(.001)),float(train[c].quantile(.999))] if c!="minutes_left" else [1.,14.] for c in cols},
                          "train_windows":int(train.window.nunique()),"validation_windows":int(val.window.nunique()),
                          "validation_brier":score["brier"],"holdout":holdout,"holdout_by_minutes_left":by_time}
    return output

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--start",required=True);p.add_argument("--end",required=True)
    p.add_argument("--cache",type=Path,default=Path(".signal_cache"));p.add_argument("--output",type=Path,default=Path("signal_model.json"))
    a=p.parse_args();start,end=pd.to_datetime(a.start,utc=True),pd.to_datetime(a.end,utc=True)
    if start>=end or end>pd.Timestamp.now(tz="UTC").floor("min"):raise ValueError("Use completed dates")
    a.cache.mkdir(parents=True,exist_ok=True)
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        k=ex.submit(get_kalshi,start,end,a.cache);p=ex.submit(get_poly,start,end,a.cache);b=ex.submit(get_minutes,start,end,a.cache)
        kr,pr,bars=k.result(),p.result(),b.result()
    labels=pd.concat([kalshi_labels(kr,start,end),poly_labels(pr,start,end)],ignore_index=True).drop_duplicates(["platform","id"])
    if labels.duplicated(["platform","window"]).any():raise ValueError("Conflicting platform windows")
    rows=examples(labels,bars)
    result={"version":1,"start":start.isoformat(),"end":end.isoformat(),"source":"Coinbase 1m closed candles + official resolved Kalshi and Chainlink TWAP Polymarket market records",
            "markets":labels.groupby("platform").size().to_dict(),"observations":len(rows),"minutes_expected":len(bars),"minutes_present":int(bars.close.notna().sum()),
            "caveat":"Opening threshold from historical resolved metadata; historical publication time unverified. No quote or fee backtest. Multiple observations per window are not independent.",
            "models":fit_models(rows,start,end)}
    a.output.write_text(json.dumps(result,indent=2)+"\n");print(json.dumps(result,indent=2))
if __name__=="__main__":main()
