"""Forward V2 capture/settlement ledger, independent of every V1/lab/weather file."""
import json
import os
import sys
from pathlib import Path
from datetime import timedelta
from platform_settlement_collector import now,dt,floor_window,settle_observations
from research_signal import get_json
from v2_data import (VENUES,CHECKPOINTS,contract_cost,data_features,gather, timestamp_age,
                     v1_features,v1_probability,load_model)
from v2_model import freeze,decide,key

HISTORY=Path("v2_history")
MODELS=Path("v2_models.json")
VERSION=1

def atomic_write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    with tmp.open("w",encoding="utf-8") as handle:
        json.dump(value,handle,separators=(",",":"),allow_nan=False)
        handle.write("\n")
    os.replace(tmp,path)

def load_rows(path=HISTORY):
    rows=[]
    for f in sorted(path.glob("????-??-??.json")):
        d=json.loads(f.read_text())
        if d.get("version")!=VERSION: raise ValueError("Unexpected V2 ledger version")
        rows.extend(d["rows"])
    seen=set()
    for r in rows:
        k=(r["platform"],r["window_start_utc"],r["checkpoint"])
        if k in seen: raise ValueError("Duplicate V2 checkpoint")
        seen.add(k)
    return rows

def save_days(rows,days,path=HISTORY):
    for day in sorted(days):
        out=[r for r in rows if r["window_start_utc"][:10]==day]
        atomic_write(path/(day+".json"),dict(version=VERSION,rows=out))

def load_models(path=MODELS):
    if not path.exists(): return {}
    result=json.loads(path.read_text())
    if result.get("version")!=VERSION: raise ValueError("Unexpected V2 model version")
    return result["models"]

def save_models(models,path=MODELS):
    atomic_write(path,dict(version=VERSION,models=models))

def fresh_costs(venue,decision):
    result={};quotes={}
    for side,q in venue["quotes"].items():
        fresh=q
        if fresh:
            try:
                timestamp_age(q["received"],decision,20)
                if q.get("exchange_time"): timestamp_age(q["exchange_time"],decision,20)
            except (ValueError,TypeError,KeyError): fresh=None
        quotes[side]=fresh
        result[side]=contract_cost(fresh,venue["fee"])
    # Normalize the paired asks as an explicit market-price proxy, not a
    # supposedly calibrated market probability (or V2 forecast).
    a,b=quotes.get("UP"),quotes.get("DOWN")
    market=None
    if a and b and .9<=a["ask"]+b["ask"]<=1.3:
        market=a["ask"]/(a["ask"]+b["ask"])
    return quotes,result,market

def marker(rows,row):
    previous=[r for r in rows if r["platform"]==row["platform"] and r["window_start_utc"]==row["window_start_utc"]
              and r["checkpoint"]<row["checkpoint"] and r.get("cb_direction") in ("UP","DOWN")]
    if not previous: return None
    earlier=max(previous,key=lambda r:r["checkpoint"])
    old=earlier["cb_direction"];new=row.get("cb_direction")
    if new in ("UP","DOWN") and old!=new:
        return f"Possible reversal: {old} → {new}; Coinbase crossed official opening reference"
    prior=earlier.get("paper_side")
    if prior and row.get("paper_side")!=prior:
        return f"Prior {prior} paper watch weakened or flipped; review current checkpoint"
    return None

def capture(rows,models,clock=now,collector=gather):
    started=clock();window=floor_window(started);minute=started.minute%15
    if minute not in CHECKPOINTS: return set()
    checkpoint=window+timedelta(minutes=minute)
    if not 0<=(started-checkpoint).total_seconds()<25:
        print("V2 skipped: runner started too late for fresh checkpoint");return set()
    seen={(r["platform"],r["window_start_utc"],r["checkpoint"]) for r in rows}
    todo=[v for v in VENUES if (v,window.isoformat(),minute) not in seen]
    if not todo: return set()
    data,errors=collector(window,checkpoint)
    decision=clock()
    # All features and quotes observed before this recorded timestamp and during
    # the same market window. Never save a market result from a missed checkpoint.
    if floor_window(decision)!=window or not 0<=(decision-checkpoint).total_seconds()<45:
        print("V2 skipped: capture exceeded live checkpoint; never backfilled");return set()
    for venue in todo:
        snap=data.get(venue)
        row=dict(version=VERSION,platform=venue,checkpoint=minute,minutes_remaining=15-minute,
                 window_start_utc=window.isoformat(),target_utc=(window+timedelta(minutes=15)).isoformat(),
                 observed_utc=decision.isoformat(),started_utc=started.isoformat(),status="unavailable",
                 features=None,cb_direction=None,kr_direction=None,market_probability=None,v1_probability=None,
                 source_errors={k:v for k,v in errors.items() if k not in VENUES or k==venue})
        if snap is not None:
            quotes,costs,market=fresh_costs(snap,decision)
            row.update(market_id=snap["market_id"],official_open=snap["reference"],status="pending",
                       quotes=quotes,costs=costs,market_probability=market,fee_schedule=snap["fee"],
                       venue_observed_utc=snap["observed"])
            if "candles" in data:
                try:
                    f=v1_features(data["candles"]["raw"],snap["reference"],window,decision)
                    row["v1_probability"]=v1_probability(load_model(venue),f)
                except (OSError,ValueError,KeyError,TypeError): pass
            # Keep compact point-in-time audit features, not full order books.
            audit={k:data[k] for k in ("coinbase","kraken","trades") if k in data}
            if "candles" in data:
                audit["candles"]={"received":data["candles"]["received"],**data["candles"]["vol"]}
            row["market_data"]=audit
            try:
                if not 0<=(decision-dt(snap["observed"])).total_seconds()<=25: raise ValueError("Venue snapshot stale")
                f,cb,kr=data_features(data,snap,window,checkpoint,decision)
                row.update(features=f,cb_direction=cb,kr_direction=kr,leader_direction=cb)
            except (ValueError,KeyError,TypeError) as exc:
                row["source_errors"]["features"]=str(exc)[:160]
        row.setdefault("leader_direction","UNAVAILABLE")
        row.update(decide(row,models.get(key(venue,minute))))
        row["reversal"]=marker(rows,row)
        if minute in (10, 13):
            try:
                from v3 import assess
                row["v3"] = assess(row, data.get("candles", {}).get("raw", []), checkpoint, rows)
                if minute == 10 and row["v3"].get("trial31"):
                    row["v3"]["forward_5m"] = True
            except Exception as exc:
                # A research failure must never suppress the existing V2 capture.
                print(f"::warning::V3 assessment skipped: {exc}")
                row["v3"] = dict(version=1, entry=False, candidate=False, reasons=["Assessment unavailable"])
            try:
                from v3 import benchmark
                row["benchmark"] = benchmark(row, rows)
            except Exception as exc:
                print(f"::warning::Lead benchmark skipped: {exc}")
        rows.append(row)
        print(f"V2 {venue} {15-minute}m left: {row['signal']}; source errors: {row['source_errors']}")
    return {window.date().isoformat()}

def resolve(rows,clock=now,get=get_json,limit=4):
    stamp=clock()
    due=[r for r in rows if r["status"]=="pending" and dt(r["target_utc"])+timedelta(minutes=1)<=stamp]
    groups={}
    for r in due: groups.setdefault((r["platform"],r["market_id"]),[]).append(r)
    # Prioritize recent, but rotate older unresolved markets for coverage.
    keys=list(groups)
    if not keys: return set()
    offset=int(stamp.timestamp()//300)%len(keys)
    recent=keys[-2:];rotate=keys[offset:]+keys[:offset]
    selected=list(dict.fromkeys(recent+rotate))[:limit]
    dirty=set()
    for k in selected:
        if (clock()-stamp).total_seconds()>12: break
        batch=groups[k]
        cache={}
        def cached_get(url,params=None):
            cachekey=(url,str(params))
            if cachekey not in cache: cache[cachekey]=get(url,params)
            return cache[cachekey]
        settle_observations(batch,getter=cached_get,clock=clock)
        for row in batch:
            if row["status"]!="pending": dirty.add(row["window_start_utc"][:10])
    return dirty

def main(mode):
    rows=load_rows();models=load_models()
    if mode=="capture":
        dirty=capture(rows,models)
        save_days(rows,dirty)
    elif mode=="settle":
        dirty=resolve(rows)
        save_days(rows,dirty)
        existing=set(models)
        freeze(rows,models,now())
        if set(models)!=existing: save_models(models)
    else: raise SystemExit("Usage: python v2_tracker.py [capture|settle]")
    print(f"V2 ledger: {len(rows)} checkpoints, {len(models)} frozen model groups")

if __name__=="__main__":
    main(sys.argv[1] if len(sys.argv)==2 else "")
