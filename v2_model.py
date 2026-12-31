"""Frozen V2 fit and forward scoring. No tune-on-test or retroactive paper calls."""
import math
from datetime import datetime
import numpy as np
from v2_data import FEATURES, SHARES

MIN_WINDOWS=300
TRAIN=180
CAL=60
MIN_CLASS=10
VERSION=1

def key(venue,minute):
    return f"{venue}:{minute}"

def sigmoid(z):
    return 1/(1+np.exp(-np.clip(z,-40,40)))

def logistic_fit(x,y,penalty=.1):
    """Deterministic L2-regularized logistic; fixed settings, never tuned on test."""
    n=len(y)
    w=np.zeros(x.shape[1],dtype=float);b=0.
    # Standardized features clipped at 5, safe gradient step.
    for _ in range(700):
        e=sigmoid(x@w+b)-y
        w-=.025*((x.T@e)/n+penalty*w)
        b-=.025*float(np.mean(e))
    return w,float(b)

def mat(rows,cols):
    x=np.array([[r["features"][c] for c in cols] for r in rows],dtype=float)
    if not np.isfinite(x).all(): raise ValueError("Nonfinite fit input")
    return x

def fit_core(train,cal,cols):
    x=mat(train,cols)
    center=x.mean(axis=0); scale=x.std(axis=0)
    scale=np.where(scale>1e-12,scale,1.)
    transform=lambda a:np.clip((a-center)/scale,-5,5)
    y=np.array([int(r["official_outcome"]=="UP") for r in train])
    w,b=logistic_fit(transform(x),y)
    # Platt calibration on strictly later, disjoint windows. One-dimensional
    # logistic map; calibrator fitted only on validation, never on hold-out.
    scores=transform(mat(cal,cols))@w+b
    cy=np.array([int(r["official_outcome"]=="UP") for r in cal])
    cw,cb=logistic_fit(np.clip(scores,-15,15).reshape(-1,1),cy,penalty=.02)
    return dict(columns=list(cols),center=center.tolist(),scale=scale.tolist(),
                weights=w.tolist(),intercept=b,cal_weight=float(cw[0]),cal_intercept=cb,
                lo=x.min(axis=0).tolist(),hi=x.max(axis=0).tolist())

def estimate(core,features,guard=False):
    x=np.array([features[c] for c in core["columns"]],dtype=float)
    if not np.isfinite(x).all(): raise ValueError("Invalid feature")
    lo=np.array(core["lo"]); hi=np.array(core["hi"])
    if guard and np.any((x<lo)|(x>hi)): raise ValueError("Outside training range")
    z=np.clip((x-np.array(core["center"]))/np.array(core["scale"]),-5,5)
    raw=float(z@np.array(core["weights"])+core["intercept"])
    return float(np.clip(sigmoid(core["cal_weight"]*np.clip(raw,-15,15)+core["cal_intercept"]),.01,.99))

def metrics(rows,probs):
    y=np.array([int(r["official_outcome"]=="UP") for r in rows])
    p=np.array(probs,dtype=float)
    return dict(n=len(y),brier=float(np.mean((p-y)**2)),
                accuracy=float(np.mean((p>=.5)==y)),
                log_loss=float(-np.mean(y*np.log(np.clip(p,.001,.999))+(1-y)*np.log(np.clip(1-p,.001,.999)))))

def eligible(row):
    try:
        return (row["status"]=="completed" and row["official_outcome"] in ("UP","DOWN")
            and row.get("features") is not None and row.get("market_probability") is not None
            and row.get("checkpoint") in (5,10,13)
            and all(math.isfinite(row["features"][c]) for c in FEATURES)
            and 0<row["market_probability"]<1)
    except (ValueError,TypeError,KeyError): return False

def freeze(rows,models,stamp):
    """One first chronological 180/60/60 split per venue/horizon, then never refit V2."""
    from v2_data import VENUES,CHECKPOINTS
    before=stamp.isoformat()
    for venue in VENUES:
        for minute in CHECKPOINTS:
            k=key(venue,minute)
            if k in models: continue
            unique={}
            for r in sorted(rows,key=lambda r:r["window_start_utc"]):
                if (r.get("platform")==venue and r.get("checkpoint")==minute and eligible(r)
                    and r.get("checked_utc","")<=before and r.get("target_utc","")<before
                    and r.get("checked_utc") and r.get("target_utc")):
                    unique.setdefault(r["window_start_utc"],r)
            pool=list(unique.values())
            if len(pool)<MIN_WINDOWS: continue
            # First 300 eligible settled windows, no repeated checking against
            # different held-out samples; first model is permanently frozen.
            sample=pool[:MIN_WINDOWS]
            train=sample[:TRAIN];cal=sample[TRAIN:TRAIN+CAL];test=sample[TRAIN+CAL:]
            record=dict(version=VERSION,platform=venue,checkpoint=minute,seen_through=sample[-1]["window_start_utc"],
                        frozen_at=before,train=len(train),calibration=len(cal),holdout_size=len(test),enabled=False)
            if any(min(sum(r["official_outcome"]=="UP" for r in split),
                       sum(r["official_outcome"]=="DOWN" for r in split))<MIN_CLASS for split in (train,cal,test)):
                record.update(reason="Frozen but insufficient both outcome classes in chronological blocks")
                models[k]=record
                continue
            core=fit_core(train,cal,FEATURES)
            baseline=fit_core(train,cal,("normalized_lead",))
            v2=metrics(test,[estimate(core,r["features"]) for r in test])
            lead=metrics(test,[estimate(baseline,r["features"]) for r in test])
            market=metrics(test,[r["market_probability"] for r in test])
            # Predeclared gate; require improvement on both baselines, not merely
            # high directional accuracy. A failed gate freezes a disabled model.
            enabled=bool(v2["brier"]<min(lead["brier"],market["brier"]) and core["cal_weight"]>0)
            record.update(core=core,lead_core=baseline,holdout={"v2":v2,"lead":lead,"market":market},enabled=enabled,
                          reason="Passed fixed held-out Brier gate" if enabled else "No held-out Brier advantage over both baselines")
            models[k]=record
    return models

def decide(row,model):
    """Frozen checkpoint-time decision. No model or cost -> no paper signal."""
    result=dict(probability=None,lead_probability=None,paper_side=None,paper_cost=None,signal="Warmup – collecting data")
    if row.get("features") is None:
        result["signal"]="No signal – feature data incomplete"
        return result
    if model is None: return result
    if (model.get("version")!=VERSION or model["platform"]!=row["platform"]
        or model["checkpoint"]!=row["checkpoint"]
        or row["window_start_utc"]<=model["seen_through"]
        or row["window_start_utc"]<=model["frozen_at"]):
        result["signal"]="No signal – not an unseen later window"
        return result
    if not model.get("enabled"):
        result["signal"]="No signal – model did not pass holdout gate"
        return result
    try:
        p=estimate(model["core"],row["features"],guard=True)
        base=estimate(model["lead_core"],row["features"],guard=True)
    except (ValueError,KeyError,TypeError):
        result["signal"]="No signal – outside training range"
        return result
    result.update(probability=p,lead_probability=base,signal="No signal – expected value below filter")
    side="UP" if p>=.5 else "DOWN"
    confidence=max(p,1-p)
    if row["cb_direction"]!=row["kr_direction"] or row["cb_direction"]=="TIED":
        result["signal"]="No signal – exchanges disagree on lead"
        return result
    cost=(row.get("costs") or {}).get(side)
    if not cost:
        result["signal"]="No signal – fresh ask, fee or depth missing"
    elif confidence>=.70 and confidence-cost["unit_cost"]>=.05:
        result.update(paper_side=side,paper_cost=cost,signal=f"Paper watch {side} – calibrated estimate clears cost stress")
    return result

def forward_results(rows,venue,minute):
    # Separate by venue/horizon. One record per settlement window; never pool
    # overlapping 10/5/2-minute predictions as independent observations.
    unique={}
    for r in rows:
        if (r["platform"]==venue and r["checkpoint"]==minute and r["status"]=="completed"
            and r.get("probability") is not None):
            unique.setdefault(r["window_start_utc"],r)
    a=list(unique.values())
    paper=[r for r in a if r.get("paper_side") and r.get("paper_cost")]
    paid=sum(r["paper_cost"]["unit_cost"]*r["paper_cost"]["shares"] for r in paper)
    winnings=sum(r["paper_cost"]["shares"] for r in paper if r["paper_side"]==r["official_outcome"])
    stats=dict(windows=len(a),paper=len(paper),wins=sum(r["paper_side"]==r["official_outcome"] for r in paper),
               paid=paid,net=winnings-paid,roi=(winnings-paid)/paid if paid else None)
    matched=[r for r in a if r.get("market_probability") is not None and r.get("lead_probability") is not None]
    if matched:
        stats["v2"]=metrics(matched,[r["probability"] for r in matched])
        stats["market"]=metrics(matched,[r["market_probability"] for r in matched])
        stats["lead"]=metrics(matched,[r["lead_probability"] for r in matched])
    return stats
