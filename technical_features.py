"""Candidate technical-analysis features based only on completed BTC candles."""
import math

def ema(values, period):
    alpha = 2 / (period + 1)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1 - alpha) * out
    return out

def calculate_features(candles, now_epoch):
    """Coinbase candles [start, low, high, open, close, volume], UTC seconds."""
    closed = sorted([c for c in candles if int(c[0]) + 60 <= now_epoch], key=lambda c: c[0])
    if len(closed) < 30:
        raise ValueError("Need 30 closed candles")
    # Only use a consecutive suffix; never silently fill gaps.
    start = len(closed) - 1
    while start > 0 and int(closed[start][0]) - int(closed[start-1][0]) == 60:
        start -= 1
    closed = closed[start:]
    if len(closed) < 30 or now_epoch - int(closed[-1][0]) > 180:
        raise ValueError("Closed candles missing or stale")
    closes = [float(c[4]) for c in closed]
    volumes = [float(c[5]) for c in closed]
    lows = [float(c[1]) for c in closed]
    highs = [float(c[2]) for c in closed]
    if any(not math.isfinite(v) for v in closes+volumes+lows+highs):
        raise ValueError("Invalid candles")
    if min(closes+lows+highs)<=0 or min(volumes)<0 or any(lo>hi for lo,hi in zip(lows,highs)):
        raise ValueError("Invalid candles")
    changes = [b-a for a,b in zip(closes[-15:-1],closes[-14:])]
    gain = sum(max(v,0) for v in changes)/14
    loss = sum(max(-v,0) for v in changes)/14
    rsi = 50 if gain == loss == 0 else (100 if loss == 0 else 100-100/(1+gain/loss))
    prior_lo,prior_hi=min(lows[-21:-1]),max(highs[-21:-1])
    prior_vol=sum(volumes[-21:-1])/20
    return {
        "rsi_14": rsi,
        "ema_9_21_gap_pct": 100*(ema(closes,9)/ema(closes,21)-1),
        "range_position_pct": 100*(closes[-1]-prior_lo)/(prior_hi-prior_lo) if prior_hi>prior_lo else None,
        "volume_vs_20m": volumes[-1]/prior_vol if prior_vol>0 else None,
    }
