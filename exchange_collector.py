"""Read-only BTC/USD research snapshots; never submit orders or change forecasts."""
import csv
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

FILE = Path("exchange_snapshots.csv")
SOURCES = {
    "coinbase": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
    "kraken": "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
    "binance_us": "https://api.binance.us/api/v3/ticker/24hr?symbol=BTCUSD",
}
FIELDS = ["slot_utc", "request_utc", "observed_utc", "source", "pair",
          "last_usd", "bid_usd", "ask_usd", "mid_usd", "spread_bps",
          "volume_24h_btc", "status", "error"]

def utcnow():
    return datetime.now(timezone.utc)

def slot_at(when):
    return when.replace(minute=when.minute // 5 * 5, second=0, microsecond=0).isoformat()

def fetch(url):
    req = Request(url, headers={"User-Agent": "BTC-Research-Tracker/1.0"})
    with urlopen(req, timeout=12) as response:
        return json.load(response)

def parse(source, data):
    if source == "coinbase":
        raw = data["price"], data["bid"], data["ask"], data["volume"]
    elif source == "kraken":
        if data.get("error"):
            raise ValueError("Kraken returned an API error")
        ticker, = data["result"].values()
        raw = ticker["c"][0], ticker["b"][0], ticker["a"][0], ticker["v"][1]
    elif source == "binance_us":
        if data["symbol"] != "BTCUSD":
            raise ValueError("Unexpected symbol")
        raw = data["lastPrice"], data["bidPrice"], data["askPrice"], data["volume"]
    else:
        raise ValueError("Unknown source")
    last, bid, ask, volume = map(float, raw)
    if not all(math.isfinite(x) for x in (last, bid, ask, volume)):
        raise ValueError("Nonfinite quote")
    if min(last, bid, ask) <= 0 or ask < bid or volume < 0:
        raise ValueError("Invalid quote")
    mid = (bid + ask) / 2
    return {"last_usd": last, "bid_usd": bid, "ask_usd": ask,
            "mid_usd": mid, "spread_bps": (ask - bid) / mid * 10000,
            "volume_24h_btc": volume}

def collect_one(source, slot, get=fetch):
    row = {"slot_utc": slot, "request_utc": utcnow().isoformat(),
           "source": source, "pair": "BTC/USD"}
    try:
        row.update(parse(source, get(SOURCES[source])))
        row.update(status="ok", error="")
    except Exception as exc:
        # Record missing data instead of making up a quote.
        row.update(status="error", error=type(exc).__name__)
        print(f"::warning::{source}: {type(exc).__name__}")
    row["observed_utc"] = utcnow().isoformat()
    return row

def collect(path=FILE, get=fetch, now=None):
    slot = slot_at(now or utcnow())
    existing = set()
    if path.exists():
        with path.open(newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != FIELDS:
                raise ValueError("Unexpected existing CSV schema")
            existing = {(row["slot_utc"], row["source"]) for row in reader}
    pending = [source for source in SOURCES if (slot, source) not in existing]
    if not pending:
        print("Already collected this slot.")
        return []
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda source: collect_one(source, slot, get), pending))
    need_header = not path.exists()
    with path.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if need_header:
            writer.writeheader()
        writer.writerows(rows)
    print(f"Collected {sum(row['status'] == 'ok' for row in rows)}/{len(rows)} sources.")
    return rows

if __name__ == "__main__":
    collect()
