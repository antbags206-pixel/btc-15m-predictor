"""Directional screening only. Timestamps are UTC minute starts, decisions use closed bars."""
import itertools
import json
import numpy as np
import pandas as pd

def bars(raw):
    df = pd.DataFrame(raw, columns=['time','low','high','open','close','volume']).astype(float)
    df = df.drop_duplicates('time').set_index('time').sort_index()
    valid = (np.isfinite(df).all(axis=1) & (df.low > 0) & (df.volume >= 0)
             & (df.low <= df[['open','close']].min(axis=1))
             & (df.high >= df[['open','close']].max(axis=1)) & (df.index % 60 == 0))
    return df[valid]

def inputs(df, at, reference):
    # Same fixed lookback in historical and forward runs. No dependence on future rows.
    t = at[:,None] + np.arange(-60,0)*60
    a = df.reindex(t.ravel()).to_numpy().reshape(len(t),60,5)
    if not np.isfinite(a).all():
        raise ValueError('Incomplete closed bars')
    low, high, _, c, volume = a.transpose(2,0,1)
    last = c[:,-1]
    lead = last - reference
    direction = np.where(lead >= 0,1,-1)
    delta = np.diff(c)
    vol = delta[:,-30:].std(axis=1)
    strength = np.abs(lead) / np.maximum(vol,1e-8)
    r = delta[:,-14:]
    rsi = 100*r.clip(min=0).sum(1)/np.maximum(abs(r).sum(1),1e-8)
    def ema(x,n):
        return pd.DataFrame(x.T).ewm(span=n,adjust=False).mean().to_numpy().T
    macd = ema(c,12)-ema(c,26)
    mid = c[:,-20:].mean(1)
    spread = c[:,-20:].std(1)
    upper = high[:,-16:-1].max(1)
    lower = low[:,-16:-1].min(1)
    def aligned(x): return direction*x > 0
    flags = {
        'RSI agrees':aligned(rsi-50), 'RSI extreme':abs(rsi-50)>20,
        'MACD agrees':aligned((macd-ema(macd,9))[:,-1]),
        'EMA 9/21 agrees':aligned((ema(c,9)-ema(c,21))[:,-1]),
        'Volume spike':volume[:,-1]>1.5*volume[:,-21:-1].mean(1),
        'Above avg volume':volume[:,-5:].mean(1)>volume[:,-25:-5].mean(1),
        '1m agrees':aligned(delta[:,-1]), '3m agrees':aligned(last-c[:,-4]),
        '5m agrees':aligned(last-c[:,-6]), '15m agrees':aligned(last-c[:,-16]),
        '3m reversal':aligned(c[:,-4]-last),
        'Outside bands':abs(last-mid)>2*spread,
        'Band trend':aligned(last-mid),
        'Range sweep':((high[:,-1]>upper)&(last<upper))|((low[:,-1]<lower)&(last>lower)),
        'Breakout':(last>upper)|(last<lower),
        'Volatility rising':delta[:,-10:].std(1)>delta[:,-40:-10].std(1),
        'Large lead':strength>=2, 'Very large lead':strength>=3,
        'Small lead':strength<1, 'Quiet':vol/last<0.0005,
    }
    return direction, flags

def screen(raw,start,end):
    df = bars(raw)
    windows = np.arange(start,end,900)
    windows = windows[np.isin(windows[:,None]+np.arange(-55,15)*60,df.index).all(1)]
    if len(windows)<500: raise ValueError('Too few continuous windows')
    ref = df.open.loc[windows].to_numpy()
    outcome = np.where(df.close.loc[windows+840].to_numpy()>=ref,1,-1)
    n = len(windows)
    train, val, test = np.split(np.arange(n),[int(n*.6),int(n*.8)])
    results = []
    tried = 0
    for minute in (5,10):
        side, flags = inputs(df,windows+minute*60,ref)
        candidates = []
        for size in (2,3):
            for names in itertools.combinations(flags,size):
                active = np.logical_and.reduce([flags[k] for k in names])
                tried += 2
                if active[train].sum()<120 or active[val].sum()<40: continue
                for sign in (1,-1):
                    hit = side*sign==outcome
                    def score(ix):
                        ids = ix[active[ix]]
                        return [len(ids),int(hit[ids].sum()),int((side[ids]==outcome[ids]).sum())]
                    a,b = score(train),score(val)
                    if a[1]/a[0] <= .5: continue
                    rank = b[1]/b[0] - 1/np.sqrt(b[0])
                    candidates.append((rank,dict(minute=minute,sign=sign,filters=names,train=a,validation=b),active,hit))
        # Freeze distinct validation selections BEFORE opening the final chronological block.
        selected = []
        seen = set()
        for _,rule,active,hit in sorted(candidates,key=lambda x:-x[0]):
            key = active[:test[0]].tobytes()
            if key not in seen:
                selected.append((rule,active,hit))
                seen.add(key)
            if len(selected)==3: break
        for i,(rule,active,hit) in enumerate(selected):
            ids = test[active[test]]
            results.append(dict(rule,id=f'M{minute}-{i+1}',
                test=[len(ids),int(hit[ids].sum()),int((side[ids]==outcome[ids]).sum())],
                all_leader=int((side[test]==outcome[test]).sum())))
    return dict(start=start,end=end,windows=n,skipped=(end-start)//900-n,
                splits=list(map(len,(train,val,test))),tried=tried,rules=results)

if __name__=='__main__':
    import sys
    with open(sys.argv[1]) as f:
        report = screen(json.load(f),1796342400,1798156800)
    with open('lab_report.json','w') as f:
        json.dump(report,f,indent=2)
