"""Read-only public trade tape. No settlement oracle, trading or persistent writes."""
import json
import math
import statistics
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta,datetime,timezone
from urllib.parse import urlencode
from urllib.request import Request,urlopen
from platform_settlement_collector import now,dt,floor_window,KALSHI,POLY,kalshi_reference,poly_reference
from research_signal import get_json

TRADE_URL="https://api.exchange.coinbase.com/products/BTC-USD/trades"
PAGES=3
LIMIT=1000
LOOKBACK=180
MAX_TAPE_AGE=10
MAX_PROXY_LAG=8
HISTORY_TARGET=85
ALERT_AGE=15
ALERT_BASELINE=60
ALERT_MIN_COUNT=100
ALERT_FLOOR=25_000

def fetch_page(cursor=None):
    params={"limit":LIMIT}
    if cursor is not None: params["after"]=cursor
    req=Request(TRADE_URL+"?"+urlencode(params),headers={"User-Agent":"BTC-Research-LiveTape/1.0","Cache-Control":"no-cache"})
    with urlopen(req,timeout=3) as response:
        data=json.load(response)
        cursor=response.headers.get("CB-AFTER")
    if not isinstance(data,list): raise ValueError("Unexpected trade page")
    return data,cursor

def parse_trade(row,observed):
    stamp=dt(row["time"])
    ident=int(row["trade_id"])
    if stamp.tzinfo is None or not ident>0 or stamp>observed: raise ValueError("Invalid or future trade timestamp")
    price=float(row["price"]);size=float(row["size"])
    if not all(math.isfinite(x) and x>0 for x in (price,size,price*size)): raise ValueError("Invalid trade amount")
    if row["side"] not in ("buy","sell"): raise ValueError("Unknown trade side")
    # Coinbase's REST side is the maker side; a maker sell was a taker buy.
    return dict(id=ident,time=stamp.isoformat(),price=price,size=size,
                taker="BUY" if row["side"]=="sell" else "SELL")

def contiguous_suffix(rows):
    """Verify identical duplicate IDs, then retain only newest unbroken ID/time span."""
    unique={}
    for r in rows:
        before=unique.get(r["id"])
        if before is not None and before!=r: raise ValueError("Conflicting duplicate trade ID")
        unique[r["id"]]=r
    ordered=sorted(unique.values(),key=lambda r:r["id"])
    start=len(ordered)-1
    while start>0:
        a,b=ordered[start-1],ordered[start]
        if b["id"]!=a["id"]+1 or dt(b["time"])<dt(a["time"]): break
        start-=1
    return ordered[max(0,start):],len(ordered)-max(0,start)

def collect_tape(getter=fetch_page,clock=now):
    started=clock();cursor=None;seen=set();trades=[];pages=0;warning=None
    for _ in range(PAGES):
        if (clock()-started).total_seconds()>=5:
            warning="Pagination time budget reached";break
        try:
            raw,next_cursor=getter(cursor)
            received=clock()
            if not raw: break
            records=[parse_trade(r,received) for r in raw]
            trades.extend(records);pages+=1
        except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
            if not trades: raise
            warning=f"Older page unavailable: {type(exc).__name__}"
            break
        if min(dt(r["time"]) for r in trades)<started-timedelta(seconds=HISTORY_TARGET): break
        if not next_cursor or next_cursor in seen:
            warning="No further verified pagination cursor";break
        seen.add(next_cursor);cursor=next_cursor
    if not trades: raise ValueError("No public matches returned")
    # Pagination looks backwards. If older-page requests consumed a few
    # seconds, refresh the head once within the bounded request budget.
    if ((clock()-max(dt(r["time"]) for r in trades)).total_seconds()>3
        and (clock()-started).total_seconds()<7):
        try:
            raw,_=getter(None);received=clock()
            records=[parse_trade(r,received) for r in raw]
            trades.extend(records);pages+=1
        except (OSError,ValueError,TypeError,KeyError,OverflowError):
            warning="Fresh head refresh unavailable"
    ordered,count=contiguous_suffix(trades)
    observed=clock()
    if not ordered: raise ValueError("No contiguous recent trades")
    cutoff=observed-timedelta(seconds=LOOKBACK+5)
    # Keep one earlier observation to establish the left boundary.
    first=next((i for i,r in enumerate(ordered) if dt(r["time"])>=cutoff),len(ordered))
    ordered=ordered[max(0,first-1):]
    return dict(trades=ordered,observed=observed.isoformat(),pages=pages,unbroken=count,
                oldest=ordered[0]["time"],latest=ordered[-1]["time"],warning=warning)

def tape_fresh(tape,current):
    try:
        observed=dt(tape["observed"]);last=dt(tape["latest"])
        return 0<=(current-observed).total_seconds()<=MAX_TAPE_AGE and 0<=(current-last).total_seconds()<=MAX_TAPE_AGE
    except (ValueError,TypeError,KeyError): return False

def epoch(t):
    return math.floor(t.timestamp())

def utc(t):
    return datetime.fromtimestamp(t,timezone.utc)

def intervals(rows,width):
    grouped={}
    for r in rows:
        bucket=epoch(dt(r["time"]))//width*width
        grouped.setdefault(bucket,[]).append(r)
    return grouped

def candles10(tape,current):
    """Actual match OHLC only; completed buckets bracketed by contiguous trade IDs."""
    rows=tape["trades"]
    if not rows:return []
    first=dt(rows[0]["time"]);last=dt(rows[-1]["time"])
    bins=intervals(rows,10);result=[]
    oldest=(epoch(current)-LOOKBACK)//10*10
    for start,trades in sorted(bins.items()):
        begin,end=utc(start),utc(start+10)
        if start<oldest or first>=begin or begin>current: continue
        complete=last>=end and current>=end
        # Only show the current in-progress bucket when it actually has prints.
        # Never pretend older incomplete buckets are closed.
        if not complete and not (begin<=current<end and last>=begin): continue
        prices=[r["price"] for r in trades]
        result.append(dict(start=begin.isoformat(),end=end.isoformat(),open=prices[0],high=max(prices),
                           low=min(prices),close=prices[-1],volume=sum(r["size"] for r in trades),count=len(trades),
                           complete=complete,direction="UP" if prices[-1]>=prices[0] else "DOWN"))
    return result

def final_minute(tape,target,current):
    """Equal-weight mean of actual one-second Coinbase trade closes; NOT official.

    The interval is [target-60s,target), observed only through the last complete
    exchange-timestamp second. No carry-forward/interpolation; require every
    contributing second and a continuous trade-ID bracket, >=10 elapsed seconds.
    """
    begin=target-timedelta(seconds=60)
    wall_end=min(target,utc(epoch(current)))
    wall_elapsed=max(0,int((wall_end-begin).total_seconds()))
    result=dict(average=None,expected=0,covered=0,wall_elapsed=wall_elapsed,complete=False,
                start=begin.isoformat(),end=None,reason="Waiting for final minute")
    if wall_elapsed==0:return result
    if not tape_fresh(tape,current): return dict(result,reason="Trade tape stale; proxy withheld")
    rows=tape["trades"]
    if not rows:return dict(result,reason="No observed trade data")
    first,last=dt(rows[0]["time"]),dt(rows[-1]["time"])
    end=min(target,utc(epoch(last)),wall_end)
    expected=max(0,int((end-begin).total_seconds()))
    result.update(expected=expected,end=end.isoformat())
    if expected==0:return dict(result,reason="Waiting for completed trade seconds")
    groups=intervals(rows,1)
    prices=[groups[s][-1]["price"] for s in range(epoch(begin),epoch(end)) if groups.get(s) and first<utc(s)]
    result["covered"]=len(prices)
    if (wall_end-end).total_seconds()>MAX_PROXY_LAG:
        return dict(result,reason="Trade data lags elapsed seconds; proxy withheld")
    if first>=begin or len(prices)!=expected:
        return dict(result,reason="Incomplete contiguous one-second coverage; proxy withheld")
    if expected<10:return dict(result,reason="Need at least 10 complete observed seconds")
    return dict(result,average=statistics.fmean(prices),complete=expected==60,
                reason="All contributing seconds observed; Coinbase-only proxy")

def required_remaining_mean(proxy,reference):
    # Arithmetic necessary average of yet-unobserved proxy seconds, not a
    # forecast or venue's official index value.
    n=proxy.get("covered",0);avg=proxy.get("average")
    if avg is None or not 0<n<60 or n!=proxy.get("expected") or not math.isfinite(reference) or reference<=0:
        return None
    return (60*reference-n*avg)/(60-n)

def nearest_percentile(values,p):
    ordered=sorted(values)
    return ordered[max(0,math.ceil(p*len(ordered))-1)]

def large_matches(tape,current):
    """Up to five unusual recent individual matches; prior-only size comparison."""
    if not tape_fresh(tape,current):return [],"Tape stale; alerts withheld"
    rows=tape["trades"]
    if not rows:return [],"No recent matches"
    seconds=[dt(r["time"]).timestamp() for r in rows]
    if (current-dt(rows[0]["time"])).total_seconds()<ALERT_BASELINE:
        return [],"Need 60 seconds of contiguous prior trade-size context"
    # Bound work: test the 20 largest fresh individual matches, not aggregate
    # orders or claims about identities/intent.
    lo=bisect_left(seconds,current.timestamp()-ALERT_AGE)
    candidates=sorted(range(lo,len(rows)),key=lambda i:rows[i]["price"]*rows[i]["size"],reverse=True)[:20]
    alerts=[];has_baseline=False
    for i in candidates:
        r=rows[i];t=seconds[i]
        start=t-ALERT_BASELINE
        if seconds[0]>=start:continue
        j=bisect_left(seconds,start)
        # Exclude same timestamp and candidate, using only strictly earlier trades.
        end=bisect_left(seconds,t)
        prior=[a["price"]*a["size"] for a in rows[j:end]]
        if len(prior)<ALERT_MIN_COUNT:continue
        has_baseline=True
        threshold=max(ALERT_FLOOR,nearest_percentile(prior,.99),8*statistics.median(prior))
        notional=r["price"]*r["size"]
        if notional>=threshold:
            alerts.append(dict(r,notional=notional,threshold=threshold,baseline_count=len(prior)))
    return alerts[:5],("Prior 60-second threshold applied" if has_baseline else "Need >=100 prior matches covering 60 seconds")

def new_alert_ids(alerts,seen,current):
    """Session dedupe; no toast on stale tape or an already displayed match."""
    state=set(seen);new=[]
    for a in alerts:
        if 0<=(current-dt(a["time"])).total_seconds()<=ALERT_AGE and a["id"] not in state:
            new.append(a);state.add(a["id"])
    return new,sorted(state)[-300:]

def read_reference(venue,window,getter=get_json,clock=now):
    if venue=="Kalshi":
        d=getter(KALSHI,{"series_ticker":"KXBTC15M","status":"open","limit":100})
        m=next(m for m in d["markets"] if dt(m["open_time"])==window and m["status"]=="active" and not m["result"])
        info=kalshi_reference(m,window)
        rule="CF Benchmarks BRTI final 60-second average"
    elif venue=="Polymarket":
        slug=f"btc-updown-15m-{int(window.timestamp())}"
        d=getter(POLY+slug)
        info=poly_reference(d,window)
        if info["market"]["closed"] or info["market"].get("acceptingOrders") is False:
            raise ValueError("Market not active")
        rule="Chainlink 60-second TWAP (current contract rule)"
    else:raise ValueError("Unknown venue")
    observed=clock()
    if floor_window(observed)!=window:raise ValueError("Window changed")
    return dict(market_id=info["id"],reference=info["ref"],rule=rule,
                window=window.isoformat(),observed=observed.isoformat())

def panel_snapshot(window):
    tape=None;refs={};errors={}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures={pool.submit(collect_tape):"tape",
                 **{pool.submit(read_reference,v,window):v for v in ("Kalshi","Polymarket")}}
        for future in as_completed(futures):
            k=futures[future]
            try:
                value=future.result()
                if k=="tape":tape=value
                else:refs[k]=value
            except (OSError,ValueError,KeyError,TypeError,StopIteration,OverflowError) as exc:
                errors[k]=f"{type(exc).__name__}: {str(exc)[:120]}"
    return dict(tape=tape,refs=refs,errors=errors,window=window.isoformat())
