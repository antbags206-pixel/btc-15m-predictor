"""BTC V2 public, point-in-time market data. Read-only; no order APIs."""
import math
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta, datetime, timezone
from decimal import Decimal, ROUND_CEILING
from platform_settlement_collector import now, dt, floor_window, KALSHI, POLY, kalshi_reference, poly_reference
from research_signal import get_json, parse_array, features as v1_features, probability as v1_probability, load_model

CB = "https://api.exchange.coinbase.com/products/BTC-USD"
KRAKEN = "https://api.kraken.com/0/public/Depth"
POLY_BOOK = "https://clob.polymarket.com/book"
K_SERIES = KALSHI.rsplit("/",1)[0]+"/series/KXBTC15M"
VENUES = ("Kalshi","Polymarket")
CHECKPOINTS = (5,10,13)  # minutes elapsed = 10, 5, 2 remaining
SHARES = 10
SLIPPAGE = .01  # USD/share conservative fixed paper stress, not a promised fill
FEATURES = ("normalized_lead","volatility","momentum5","trade_pressure","cb_depth",
            "kr_depth","depth_agreement","cross_basis","cross_lead_agrees",
            "candle_age_min","quote_delay_sec")

def num(value,low=0,high=math.inf):
    value = float(value)
    if not math.isfinite(value) or not low<=value<=high:
        raise ValueError("Out-of-range number")
    return value

def positive(value):
    val = num(value)
    if val<=0: raise ValueError("Nonpositive value")
    return val

def timestamp_age(stamp,observed,limit):
    age = (observed-dt(stamp)).total_seconds()
    if not 0<=age<=limit: raise ValueError("Stale or future exchange timestamp")

def request(get,url,params,clock):
    started=clock()
    data=get(url,params)
    received=clock()
    if not 0<=(received-started).total_seconds()<=12:
        raise ValueError("Slow or invalid public response")
    return data,received

def ratio(buy,sell):
    if buy+sell<=0: raise ValueError("No usable volume")
    return (buy-sell)/(buy+sell)

def orderbook(raw):
    def side(items):
        p={}
        for row in items:
            price,size=positive(row[0]),positive(row[1])
            if price in p: raise ValueError("Duplicate book level")
            p[price]=size
        if not p: raise ValueError("Empty book")
        return p
    bids,asks=side(raw["bids"]),side(raw["asks"])
    bid,ask=max(bids),min(asks)
    if not bid<ask: raise ValueError("Crossed book")
    mid=(bid+ask)/2
    if (ask-bid)/mid>.002: raise ValueError("Abnormal spread")
    # Compare the same top 20 aggregated levels within 10 bps of the midpoint.
    b=sum(bids[p] for p in sorted(bids,reverse=True)[:20] if p>=mid*.999)
    a=sum(asks[p] for p in sorted(asks)[:20] if p<=mid*1.001)
    if not (b>0 and a>0): raise ValueError("Thin book")
    return {"mid":mid,"bid":bid,"ask":ask,"depth":ratio(b,a),"bid_qty":b,"ask_qty":a}

def trade_flow(raw,received):
    buy=sell=0.; stamps=[]; seen=set()
    for trade in raw[:100]:
        stamp=dt(trade["time"])
        age=(received-stamp).total_seconds()
        if age<0: raise ValueError("Future trade")
        if age>60: continue
        if trade["trade_id"] in seen: continue
        seen.add(trade["trade_id"])
        qty=positive(trade["size"])
        positive(trade["price"])
        # Coinbase Exchange trade 'side' is MAKER. Maker sell = taker buy.
        if trade["side"]=="sell": buy+=qty
        elif trade["side"]=="buy": sell+=qty
        else: raise ValueError("Unknown match side")
        stamps.append(stamp)
    if len(stamps)<5 or (received-max(stamps)).total_seconds()>15:
        raise ValueError("Insufficient recent trades")
    return dict(pressure=ratio(buy,sell),buy_qty=buy,sell_qty=sell,count=len(stamps),
                first=min(stamps).isoformat(),last=max(stamps).isoformat())

def closed_vol(raw,checkpoint):
    """Use only contiguous candles already closed at the fixed decision cutoff."""
    cutoff=int(checkpoint.timestamp())
    by={int(c[0]):positive(c[4]) for c in raw if len(c)>=5 and int(c[0])%60==0 and int(c[0])+60<=cutoff}
    if not by: raise ValueError("No closed candles")
    latest=max(by)
    age=(cutoff-(latest+60))/60
    if not 0<=age<=4: raise ValueError("Closed candles too old")
    ts=[latest-60*i for i in reversed(range(31))]
    if any(t not in by for t in ts): raise ValueError("Missing contiguous candle history")
    vals=[by[t] for t in ts]
    vol=positive(statistics.stdev(math.log(b/a) for a,b in zip(vals,vals[1:])))
    return dict(volatility=vol,momentum5=math.log(vals[-1]/vals[-6]),
                candle_age_min=age,closed_at=datetime.fromtimestamp(latest+60,timezone.utc).isoformat())

def coinbase_book(get,clock):
    d,t=request(get,CB+"/book",{"level":2},clock)
    timestamp_age(d["time"],t,15)
    return {**orderbook(d),"received":t.isoformat(),"exchange_time":d["time"],"sequence":d.get("sequence")}

def kraken_book(get,clock):
    d,t=request(get,KRAKEN,{"pair":"XBTUSD","count":50},clock)
    if d["error"]: raise ValueError("Kraken API error")
    book,=d["result"].values()
    # REST Depth has per-level update times, not one snapshot timestamp. Use
    # measured request/receipt for freshness rather than inventing exchange time.
    return {**orderbook(book),"received":t.isoformat(),"exchange_time":None}

def coinbase_trades(get,clock):
    d,t=request(get,CB+"/trades",{"limit":100},clock)
    return {**trade_flow(d,t),"received":t.isoformat()}

def candle_snapshot(get,clock,checkpoint):
    d,t=request(get,CB+"/candles",{"granularity":60,
        "start":(checkpoint-timedelta(minutes=40)).isoformat(),"end":checkpoint.isoformat()},clock)
    return {"vol":closed_vol(d,checkpoint),"raw":d,"received":t.isoformat()}

def quote(price,qty):
    try:
        p=num(price,0,1); q=positive(qty)
        if not 0<p<1: return None
        return {"ask":p,"qty":q}
    except (ValueError,TypeError): return None

def kalshi_quote(m,side):
    # Kalshi binary order books may omit a NO size; an opposite-side bid
    # supplies the complementary ask only when the exact prices add to $1.
    name="yes" if side=="UP" else "no"
    other="no" if name=="yes" else "yes"
    direct=quote(m.get(name+"_ask_dollars"),m.get(name+"_ask_size_fp"))
    if direct:
        direct["size_source"]="direct ask size"
        return direct
    try:
        p=Decimal(str(m[name+"_ask_dollars"]))
        opposite=Decimal(str(m[other+"_bid_dollars"]))
        if p+opposite!=1: return None
        derived=quote(p,m.get(other+"_bid_size_fp"))
        if derived: derived["size_source"]="exact complementary bid size"
        return derived
    except (KeyError,ValueError,TypeError,ArithmeticError): return None

def poly_ask(data,token,condition,received):
    if str(data["asset_id"])!=str(token) or data["market"]!=condition:
        raise ValueError("Wrong Polymarket book")
    stamp=datetime.fromtimestamp(float(data["timestamp"])/1000,timezone.utc).isoformat()
    timestamp_age(stamp,received,20)
    offers=[quote(o["price"],o["size"]) for o in data.get("asks",[])]
    offers=[o for o in offers if o]
    if not offers: return None
    ask=min(o["ask"] for o in offers)
    minimum=positive(data["min_order_size"])
    return {"ask":ask,"qty":sum(o["qty"] for o in offers if o["ask"]==ask),
            "min_size":minimum,"exchange_time":stamp,"received":received.isoformat()}

def poly_fee(m):
    if m.get("feesEnabled") is False: return {"kind":"poly","rate":0.,"source":"market fees disabled"}
    f=m.get("feeSchedule") or {}
    if f.get("exponent")==1 and f.get("rate") is not None and m.get("feesEnabled") is True:
        return {"kind":"poly","rate":num(f["rate"],0,1),"source":"market feeSchedule"}
    return None

def kalshi_fee(get,clock):
    try:
        d,_=request(get,K_SERIES,None,clock)
        s=d["series"]
        if s["ticker"]!="KXBTC15M" or s["fee_type"] not in ("quadratic","quadratic_with_maker_fees"):
            return None
        return {"kind":"kalshi","rate":.07*num(s["fee_multiplier"],0,10),
                "source":"series quadratic taker estimate"}
    except (OSError,ValueError,KeyError,TypeError): return None

def venue_snapshot(venue,window,get,clock):
    if venue=="Kalshi":
        with ThreadPoolExecutor(max_workers=2) as pool:
            fee_job=pool.submit(kalshi_fee,get,clock)
            d,t=request(get,KALSHI,{"series_ticker":"KXBTC15M","status":"open","limit":100},clock)
            m=next(m for m in d["markets"] if dt(m["open_time"])==window and m["status"]=="active" and not m["result"])
            ref=kalshi_reference(m,window)
            quotes={side:kalshi_quote(m,side) for side in ("UP","DOWN")}
            fee=fee_job.result()
        for q in quotes.values():
            if q: q.update(min_size=1,received=t.isoformat())
        return dict(market_id=ref["id"],reference=ref["ref"],quotes=quotes,fee=fee,observed=t.isoformat())
    slug=f"btc-updown-15m-{int(window.timestamp())}"
    e,t=request(get,POLY+slug,None,clock)
    info=poly_reference(e,window); m=info["market"]
    if m["closed"] or m.get("acceptingOrders") is not True: raise ValueError("Market not accepting orders")
    labels,tokens=parse_array(m["outcomes"]),parse_array(m.get("clobTokenIds") or m.get("positionIds"))
    if set(labels)!={"Up","Down"} or len(tokens)!=2: raise ValueError("Wrong market outcomes")
    def one(label,token):
        try:
            d,t=request(get,POLY_BOOK,{"token_id":token},clock)
            return label.upper(),poly_ask(d,token,m["conditionId"],t)
        except (OSError,ValueError,KeyError,TypeError): return label.upper(),None
    with ThreadPoolExecutor(max_workers=2) as pool:
        quotes=dict(pool.map(lambda a: one(*a),zip(labels,tokens)))
    try: fee=poly_fee(m)
    except (ValueError,TypeError): fee=None
    return dict(market_id=info["id"],reference=info["ref"],quotes=quotes,fee=fee,observed=t.isoformat())

def contract_cost(q,fee):
    # One 10-share hypothetical entry, held to official settlement, no exit fee.
    # Fail closed on a missing fee schedule or insufficient quoted depth/minimum.
    if not q or not fee or q["qty"]<SHARES or q["min_size"]>SHARES: return None
    ask=Decimal(str(q["ask"]));slip=Decimal(str(SLIPPAGE));p=ask+slip
    if not 0<p<1: return None
    rate=Decimal(str(fee["rate"]))
    # Stress fee at the worst point in [ask,ask+slippage].
    x=min(p,max(ask,Decimal(".5")))
    total=Decimal(SHARES)*rate*x*(1-x)
    quantum=Decimal(".01") if fee["kind"]=="kalshi" else Decimal(".00001")
    dollars=total.quantize(quantum,rounding=ROUND_CEILING)
    return {"ask":float(ask),"slippage":SLIPPAGE,"fee_total":float(dollars),
            "unit_cost":float(p+dollars/SHARES),"shares":SHARES,"fee_source":fee["source"]}

def data_features(shared,venue,window,checkpoint,decision):
    for k in ("coinbase","kraken","trades","candles"):
        if not 0<=(decision-dt(shared[k]["received"])).total_seconds()<=20:
            raise ValueError("Stale or future feature response")
    c=shared["coinbase"]; k=shared["kraken"]; tr=shared["trades"]; v=shared["candles"]["vol"]
    timestamp_age(c["exchange_time"],decision,20)
    timestamp_age(tr["last"],decision,20)
    # Venue reference is official, exchanges are BTC/USD proxies (not oracles).
    ref=positive(venue["reference"])
    delay=(decision-checkpoint).total_seconds()
    if not 0<=delay<45: raise ValueError("Outside V2 capture interval")
    remaining=(window+timedelta(minutes=15)-decision).total_seconds()/60
    if remaining<=0: raise ValueError("After expiry")
    cb_lead=math.log(c["mid"]/ref); kr_lead=math.log(k["mid"]/ref)
    sign=lambda x:1 if x>0 else -1 if x<0 else 0
    direction=lambda x:"UP" if x>0 else "DOWN" if x<0 else "TIED"
    vals=dict(normalized_lead=cb_lead/(v["volatility"]*math.sqrt(remaining)),
              volatility=v["volatility"],momentum5=v["momentum5"],
              trade_pressure=tr["pressure"],cb_depth=c["depth"],kr_depth=k["depth"],
              depth_agreement=sign(c["depth"])*sign(k["depth"]),
              cross_basis=math.log(k["mid"]/c["mid"]),
              cross_lead_agrees=int(sign(cb_lead)==sign(kr_lead) and sign(cb_lead)!=0),
              candle_age_min=v["candle_age_min"],quote_delay_sec=delay)
    if not all(math.isfinite(x) for x in vals.values()): raise ValueError("Invalid features")
    return vals,direction(cb_lead),direction(kr_lead)

def gather(window,checkpoint,get=get_json,clock=now):
    funcs={"coinbase":lambda:coinbase_book(get,clock),"kraken":lambda:kraken_book(get,clock),
           "trades":lambda:coinbase_trades(get,clock),"candles":lambda:candle_snapshot(get,clock,checkpoint)}
    funcs.update({v:lambda v=v:venue_snapshot(v,window,get,clock) for v in VENUES})
    data,errors={},{}
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs={pool.submit(f):k for k,f in funcs.items()}
        for future in as_completed(jobs):
            k=jobs[future]
            try: data[k]=future.result()
            except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
                errors[k]=f"{type(exc).__name__}: {str(exc)[:160]}"
    return data,errors
