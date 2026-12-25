"""One read-only observation per venue and checkpoint. No exchange credentials."""
import json
import math
import os
from pathlib import Path
from datetime import timedelta
from platform_settlement_collector import now, dt, floor_window, settle_observations
from research_signal import market_snapshot, get_json
from strategy_lab import bars, inputs, np

LEDGER = Path('lab_paper.json')
REPORT = Path('lab_report.json')
COST = .03  # fixed stress assumption for fees and slippage, per $1 face value

def limit(rule):
    n,h,_ = rule['validation']
    p = h/n
    return math.floor(100*((p+2/n-2*math.sqrt(p*(1-p)/n+1/n**2))/(1+4/n)-COST))/100

def record(rows,report,df,snapshot,minute,clock=now):
    window = dt(snapshot['window'])
    t = window+timedelta(minutes=minute)
    quote = dt(snapshot['quote_at'])
    stamp = clock()
    if not (t <= quote <= stamp < t+timedelta(seconds=60)) or (stamp-quote).total_seconds()>15:
        raise ValueError('Outside quote checkpoint')
    platform = snapshot['platform']
    if any(r['platform']==platform and r['window_start_utc']==window.isoformat()
           and r['minute']==minute for r in rows): return
    ref = snapshot['reference']
    direction,flags = inputs(df,np.array([int(t.timestamp())]),np.array([ref]))
    leader = 'UP' if direction[0]>0 else 'DOWN'
    calls = {}
    for rule in report['rules']:
        if rule['minute']!=minute: continue
        side = 'UP' if direction[0]*rule['sign']>0 else 'DOWN'
        ask = snapshot['asks'][side]
        matches = all(flags[name][0] for name in rule['filters'])
        reason = ('filters' if not matches else 'no quote' if ask is None
                  else 'price' if not 0<ask<=limit(rule) else 'paper')
        calls[rule['id']] = dict(side=side,ask=ask,action=reason,cap=limit(rule),cost=COST)
    rows.append(dict(platform=platform,market_id=snapshot['market_id'],minute=minute,
        window_start_utc=window.isoformat(),target_utc=(window+timedelta(minutes=15)).isoformat(),
        observed_utc=quote.isoformat(),official_open=float(ref),leader_direction=leader,
        status='pending',calls=calls))

def scores(rows):
    groups = {}
    for row in sorted(rows,key=lambda r:r['observed_utc']):
        if row['status']!='completed': continue
        for name,c in row['calls'].items():
            if c['action']!='paper': continue
            key = (row['platform'],name)
            s = groups.setdefault(key,dict(n=0,wins=0,paid=0,net=0,peak=0,drawdown=0))
            hit = int(c['side']==row['official_outcome'])
            paid = c['ask']+c['cost']
            s['n']+=1
            s['wins']+=hit
            s['paid']+=paid
            s['net']+=hit-paid
            s['peak']=max(s['peak'],s['net'])
            s['drawdown']=max(s['drawdown'],s['peak']-s['net'])
    return groups

def main():
    rows = json.loads(LEDGER.read_text()) if LEDGER.exists() else []
    report = json.loads(REPORT.read_text())
    start = now()
    window = floor_window(start)
    minute = start.minute%15
    if minute in (5,10):
        try:
            df = bars(get_json('https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60'))
            for platform in ('Kalshi','Polymarket'):
                try:
                    snap = market_snapshot(platform,window)
                    record(rows,report,df,dict(snap,platform=platform),minute)
                except Exception as exc:
                    print(f'::warning::{platform} skipped: {exc}')
        except Exception as exc:
            print(f'::warning::Candles unavailable: {exc}')
    def save():
        tmp = LEDGER.with_suffix('.tmp')
        tmp.write_text('[\n'+',\n'.join(json.dumps(r,allow_nan=False) for r in rows)+'\n]\n')
        os.replace(tmp,LEDGER)
    save()
    due = [r for r in rows if r['status']=='pending' and dt(r['target_utc'])+timedelta(minutes=1)<=now()]
    # Prioritize recent settlements while rotating older unresolved markets.
    if due:
        index = int(start.timestamp()//300)%len(due)
        for row in (due[-4:]+(due[index:]+due[:index])[:3] if len(due)>7 else due):
            if (now()-start).total_seconds()>24: break
            if settle_observations([row]) or row['status']!='pending': save()
    print(f'Lab checkpoints: {len(rows)}')

if __name__=='__main__':
    main()
