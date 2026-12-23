"""Coinbase research proxy for exact UTC quarter-hours, separate from live ledger.
Not actual Kalshi/Polymarket settlement data. Never sends orders.
"""
import csv
import json
import math
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

FILE = "quarter_hour_research.csv"
FIELDS = ["window_start_utc", "target_utc", "observed_utc", "minutes_left",
          "window_start_price", "observed_price", "forecast_price", "forecast_direction",
          "leader_direction", "actual_price", "actual_direction", "forecast_correct",
          "leader_correct", "checked_utc", "status"]


def utcnow():
    return datetime.now(timezone.utc)


def quarter_start(t):
    return t.replace(minute=(t.minute // 15) * 15, second=0, microsecond=0)


def get_json(url):
    with urlopen(Request(url, headers={"User-Agent": "BTC-Quarter-Hour-Research"}), timeout=20) as response:
        return json.load(response)


def get_candles(start, end):
    q = urlencode({"granularity": 60, "start": start.isoformat(), "end": end.isoformat()})
    return get_json("https://api.exchange.coinbase.com/products/BTC-USD/candles?" + q)


def get_spot():
    return float(get_json("https://api.coinbase.com/v2/prices/BTC-USD/spot")["data"]["amount"])


def direction(price, ref):
    return "UP" if price > ref else "DOWN" if price < ref else "FLAT"


def create_forecast(rows, now=utcnow, candles=get_candles, spot=get_spot):
    before = now()
    window = quarter_start(before)
    target = window + timedelta(minutes=15)
    if any(r["window_start_utc"] == window.isoformat() for r in rows):
        return False
    # Fetch only recent historical candles and record the spot after the candle fetch.
    raw = candles(window - timedelta(minutes=7), before)
    price = spot()
    observed = now()
    if quarter_start(observed) != window or target - observed < timedelta(minutes=1):
        return False
    if not math.isfinite(price) or price <= 0:
        raise ValueError("invalid spot")
    closes = {int(c[0]): float(c[4]) for c in raw if len(c) >= 5
              and int(c[0]) + 60 <= observed.timestamp()}
    ref_ts = int(window.timestamp()) - 60
    last_ts = int(observed.timestamp()) // 60 * 60 - 60
    required = [last_ts - 60*i for i in range(6)]
    if ref_ts not in closes or any(t not in closes for t in required):
        return False
    ref = closes[ref_ts]
    if any(not math.isfinite(closes[t]) or closes[t] <= 0 for t in set(required+[ref_ts])):
        return False
    # Use only fully closed candles. A fractional final minute gets proportional weight.
    mins = (target - observed).total_seconds() / 60
    whole = int(mins)
    weight = sum(0.9**i for i in range(1, whole+1)) + (mins-whole)*0.9**(whole+1)
    momentum = math.log(closes[last_ts] / closes[last_ts-300]) / 5
    pred = round(price*math.exp(momentum*weight), 2)
    ref = round(ref, 2)
    price = round(price, 2)
    rows.append({**dict.fromkeys(FIELDS, ""), "window_start_utc": window.isoformat(),
                 "target_utc": target.isoformat(), "observed_utc": observed.isoformat(),
                 "minutes_left": str(round(mins, 3)), "window_start_price": str(ref),
                 "observed_price": str(price), "forecast_price": str(pred),
                 "forecast_direction": direction(pred, ref), "leader_direction": direction(price, ref),
                 "status": "pending"})
    return True


def settle_forecasts(rows, now=utcnow, candles=get_candles):
    settled = 0
    for row in rows:
        if row["status"] != "pending":
            continue
        target = datetime.fromisoformat(row["target_utc"])
        if now() < target + timedelta(minutes=1):
            continue
        bucket = target - timedelta(minutes=1)
        try:
            raw = candles(bucket - timedelta(minutes=1), target + timedelta(minutes=1))
            match = next((c for c in raw if int(c[0]) == int(bucket.timestamp())), None)
            if match is None:
                continue
            actual = float(match[4])
            if not math.isfinite(actual) or actual <= 0:
                continue
            actual = round(actual, 2)
            actual_dir = direction(actual, float(row["window_start_price"]))
            row.update(actual_price=str(actual), actual_direction=actual_dir,
                       forecast_correct=str(actual_dir == row["forecast_direction"]),
                       leader_correct=str(actual_dir == row["leader_direction"]),
                       checked_utc=now().isoformat(), status="completed")
            settled += 1
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            print(f"::warning::Could not settle quarter-hour target {target.isoformat()}: {error}")
    return settled


def main():
    rows = []
    if os.path.exists(FILE):
        with open(FILE, newline="") as f:
            rdr = csv.DictReader(f)
            if rdr.fieldnames != FIELDS:
                raise ValueError("Unexpected quarter-hour ledger schema")
            rows = list(rdr)
    try:
        created = create_forecast(rows)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        created = False
        print(f"::warning::Could not create quarter-hour forecast: {error}")
    settled = settle_forecasts(rows)
    # Atomic replace retains the original if serialization fails.
    with open(FILE+".tmp", "w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=FIELDS)
        out.writeheader()
        out.writerows(rows)
    os.replace(FILE+".tmp", FILE)
    print(f"Quarter-hour research: created={created}, settled={settled}, records={len(rows)}")


if __name__ == "__main__":
    main()
