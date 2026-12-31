"""One read-only observation per venue and checkpoint. No exchange credentials."""
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import timedelta
from platform_settlement_collector import now, dt, floor_window, settle_observations
from research_signal import market_snapshot, get_json
from strategy_lab import bars, inputs, np

LEDGER = Path('lab_paper.json')
REPORT = Path('lab_report.json')
HEALTH = Path('lab_health.json')
CB = 'https://api.exchange.coinbase.com/products/BTC-USD/candles'
VENUES = ('Kalshi','Polymarket')
# Keep the historical strategy's exact decision boundary. Never take a late
# quote or change which closed bars the rules receive just to fill a gap.
CHECKPOINT_SECONDS = 60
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
    if not (t <= quote <= stamp < t+timedelta(seconds=CHECKPOINT_SECONDS)) or (stamp-quote).total_seconds()>15:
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

def has_checkpoint(rows, platform, window, minute):
    return any(r['platform']==platform and r['window_start_utc']==window.isoformat()
               and r['minute']==minute for r in rows)

def checkpoint_bars(t, getter=get_json):
    """Request the exact 60 closed minute bars and identify a stale/missing feed."""
    begin = t-timedelta(minutes=60)
    # Coinbase can respond with extra bars; inputs selects only the fixed cutoff.
    raw = getter(CB, {'granularity':60, 'start':begin.isoformat(), 'end':t.isoformat()})
    df = bars(raw)
    required = np.arange(int(begin.timestamp()), int(t.timestamp()), 60)
    missing = required[~np.isin(required, df.index)]
    if len(missing):
        first = t-timedelta(seconds=int(t.timestamp())-int(missing[0]))
        raise ValueError(f'Incomplete closed bars: missing {len(missing)}/60; first {first:%H:%M:%S} UTC')
    return df

def capture_checkpoint(rows, report, clock=now, wait=time.sleep,
                       getter=get_json, snapshotter=market_snapshot):
    """Try live capture within one exact checkpoint; bounded retries, no backfill."""
    start = clock()
    window = floor_window(start)
    minute = start.minute%15
    if minute not in (5,10):
        return None
    t = window+timedelta(minutes=minute)
    deadline = t+timedelta(seconds=CHECKPOINT_SECONDS)
    details = {p:('already captured' if has_checkpoint(rows,p,window,minute) else 'not attempted')
               for p in VENUES}
    todo = [p for p in VENUES if details[p]!='already captured']
    attempts = 0
    df = None
    # Use short waits to allow publication of the exact last candle. Neither a
    # subsequent candle nor a guessed price can substitute for missing data.
    while todo and clock() < deadline-timedelta(seconds=3):
        attempts += 1
        if df is None:
            try:
                df = checkpoint_bars(t,getter)
            except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
                for venue in todo:
                    details[venue] = f'Candles unavailable: {exc}'
        if df is not None and clock() < deadline-timedelta(seconds=2):
            # A slow/unavailable venue must not consume the other venue's live slot.
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {pool.submit(snapshotter,venue,window):venue for venue in todo}
                for future in as_completed(futures):
                    venue = futures[future]
                    try:
                        snap = future.result()
                        if dt(snap['window'])!=window:
                            raise ValueError('Snapshot belongs to a different window')
                        record(rows,report,df,dict(snap,platform=venue),minute,clock)
                        if not has_checkpoint(rows,venue,window,minute):
                            raise ValueError('No checkpoint recorded')
                        details[venue] = 'captured'
                    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
                        details[venue] = f'Quote or capture unavailable: {exc}'
            todo = [venue for venue in todo if details[venue]!='captured']
        if todo:
            left = (deadline-clock()).total_seconds()-3
            if left <= 0:
                break
            wait(min(4,left))
    for venue in todo:
        if details[venue]=='not attempted':
            details[venue] = 'Checkpoint started too late; never backfilled'
        print(f'::warning::{venue} checkpoint {t.isoformat()} skipped: {details[venue]}')
    return dict(checkpoint_utc=t.isoformat(), minute=minute, attempts=attempts,
                started_utc=start.isoformat(), finished_utc=clock().isoformat(), venues=details)

def checkpoint_coverage(rows, venue, current):
    """Count real samples versus elapsed fixed checkpoints in the last 24h."""
    latest = int((current-timedelta(seconds=CHECKPOINT_SECONDS)).timestamp())
    earliest = int((current-timedelta(hours=24)).timestamp())
    expected = {i for i in range((earliest//60+1)*60,latest+1,60)
                if (i//60)%15 in (5,10)}
    captured = {int(dt(r['window_start_utc']).timestamp())+60*r['minute']
                for r in rows if r['platform']==venue}
    return len(expected&captured),len(expected)

def atomic_write(path,value,lines=False):
    tmp = path.with_suffix('.tmp')
    data = ('[\\n'+',\\n'.join(json.dumps(r,allow_nan=False) for r in value)+'\\n]\\n'
            if lines else json.dumps(value,indent=2,allow_nan=False)+'\\n')
    tmp.write_text(data)
    os.replace(tmp,path)

def save_health(entry):
    entries = json.loads(HEALTH.read_text()) if HEALTH.exists() else []
    # A repeat run within a checkpoint must not hide any earlier captured venue.
    prior = next((r for r in entries if r['checkpoint_utc']==entry['checkpoint_utc']),None)
    if prior:
        for venue,status in prior['venues'].items():
            if status in ('captured','already captured'):
                entry['venues'][venue] = 'captured'
        entry['attempts']+=prior['attempts']
        entry['started_utc']=prior['started_utc']
    entries = [r for r in entries if r['checkpoint_utc']!=entry['checkpoint_utc']]
    entries.append(entry)
    atomic_write(HEALTH,sorted(entries,key=lambda r:r['checkpoint_utc'])[-192:])

def main(mode='all'):
    rows = json.loads(LEDGER.read_text()) if LEDGER.exists() else []
    report = json.loads(REPORT.read_text())
    start = now()
    if mode in ('all','capture'):
        before = len(rows)
        entry = capture_checkpoint(rows,report)
        if len(rows)>before:
            atomic_write(LEDGER,rows,lines=True)
        if entry:
            save_health(entry)
            print(f"Lab checkpoint {entry['checkpoint_utc']}: {entry['venues']}")
    if mode in ('all','settle'):
        due = [r for r in rows if r['status']=='pending' and dt(r['target_utc'])+timedelta(minutes=1)<=now()]
        # Prioritize recent settlements while rotating older unresolved markets.
        if due:
            index = int(start.timestamp()//300)%len(due)
            selected = due[-4:]+(due[index:]+due[:index])[:3] if len(due)>7 else due
            seen = set()
            for row in selected:
                if id(row) in seen:
                    continue
                seen.add(id(row))
                if (now()-start).total_seconds()>24: break
                if settle_observations([row]) or row['status']!='pending':
                    atomic_write(LEDGER,rows,lines=True)
    print(f'Lab checkpoints: {len(rows)}')

if __name__=='__main__':
    mode = sys.argv[1] if len(sys.argv)>1 else 'all'
    if mode not in ('all','capture','settle'):
        raise SystemExit('Usage: lab_paper.py [all|capture|settle]')
    main(mode)
