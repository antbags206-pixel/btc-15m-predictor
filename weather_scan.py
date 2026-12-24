"""Public Polymarket Weather feed and exploratory station comparisons."""

import gzip
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests


def get(url, **params):
    response = requests.get(
        url, params=params, timeout=(45, 65), headers={"Accept-Encoding": "gzip"}
    )
    response.raise_for_status()
    raw = response.content
    return json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)


def stations():
    data = get("https://aviationweather.gov/data/cache/stations.cache.json.gz")
    return {s["icaoId"]: s for s in data if s.get("icaoId")}


def batch(items, model):
    def coords(field):
        return ",".join(str(s[field]) for _, s in items)

    data = get(
        "https://ensemble-api.open-meteo.com/v1/ensemble",
        latitude=coords("lat"),
        longitude=coords("lon"),
        hourly="temperature_2m",
        models=model,
        timezone="auto",
        forecast_days=5,
    )
    return dict(
        zip(
            [i for i, _ in items],
            data if isinstance(data, list) else [data],
            strict=True,
        )
    )


def forecasts(ids, locations, model):
    items = [(i, locations[i]) for i in sorted(ids) if i in locations]
    result = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [
            pool.submit(batch, items[i : i + 10], model)
            for i in range(0, len(items), 10)
        ]
        for job in jobs:
            try:
                result.update(job.result())
            except (requests.RequestException, ValueError, TypeError):
                continue
    return result


def discover(fetch=get):
    """Read all active Weather-tag pages, deduplicating contracts by market ID."""
    params = dict(tag_id=84, active="true", closed="false", limit=100)
    seen = set()
    markets = {}
    while True:
        page = fetch("https://gamma-api.polymarket.com/events/keyset", **params)
        for event in page["events"]:
            for row in normalize(event):
                markets[row["ID"]] = row
        cursor = page.get("next_cursor")
        if not cursor:
            return list(markets.values())
        if cursor in seen:
            raise ValueError("Pagination stalled")
        seen.add(cursor)
        params["after_cursor"] = cursor


def normalize(event):
    slug = event["slug"]
    match = re.fullmatch(
        r"(highest|lowest)-temperature-in-.+-on-([a-z]+-\d+-\d{4})", slug
    )
    day = ""
    if match:
        try:
            day = datetime.strptime(match[2], "%B-%d-%Y").date().isoformat()
        except ValueError:
            pass
    for m in event["markets"]:
        if m.get("closed") or not m.get("active") or m.get("archived"):
            continue
        source = m.get("resolutionSource") or event.get("resolutionSource") or ""
        station = re.match(
            r"https://aviationweather\.gov/api/data/metar\?ids=([A-Z0-9]{4})&", source
        )
        desc = event.get("description") or ""
        code = (
            station[1]
            if station
            and day
            and station[1] in desc
            and "rounded to the nearest whole degree" in desc
            and "routine (METAR)" in desc
            and "local time" in desc
            else ""
        )
        try:
            binary = json.loads(m.get("outcomes") or "[]") == ["Yes", "No"]
        except (ValueError, TypeError):
            binary = False
        fee = m.get("feeSchedule") or {}
        rate = fee.get("rate") if fee.get("exponent") == 1 else None
        if m.get("feesEnabled") is False:
            rate = 0
        try:
            tokens = json.loads(m.get("clobTokenIds") or "[]")
        except (ValueError, TypeError):
            tokens = []
        yield {
            "Tokens": tokens,
            "Condition": m.get("conditionId"),
            "ID": str(m["id"]),
            "Event": event["title"],
            "Question": m.get("question"),
            "Outcome": m.get("groupItemTitle") or m.get("question"),
            "Station": code,
            "Day": day,
            "Kind": ("High" if match[1] == "highest" else "Low") if day else "Other",
            "Bid": m.get("bestBid") if binary else None,
            "Ask": m.get("bestAsk") if binary else None,
            "Updated": m.get("updatedAt"),
            "Volume": m.get("volumeNum"),
            "Fee rate": rate,
            "Open": bool(m.get("acceptingOrders")),
            "Source": source,
            "Link": "https://polymarket.com/event/" + slug,
        }


def samples(model, day, kind):
    hourly = model["hourly"]
    indices = [i for i, t in enumerate(hourly["time"]) if t[:10] == day]
    if [hourly["time"][i] for i in indices] != [
        f"{day}T{h:02d}:00" for h in range(24)
    ] or model["hourly_units"]["temperature_2m"] != "°C":
        return []
    extreme = max if kind == "High" else min
    values = []
    for key, series in hourly.items():
        if re.fullmatch(r"temperature_2m(_member\d+)?", key):
            temps = [series[i] for i in indices]
            if all(isinstance(t, (float, int)) and -100 < t < 65 for t in temps):
                values.append(extreme(temps))
    return values


def score(row, values, other, now):
    """Compare both sides at indicated asks. Stress the local forecast by ±1°C."""
    label = re.fullmatch(
        r"(-?\d+)°([CF])(?: to (-?\d+)°\2| or (below|higher))?", row["Outcome"]
    )
    bid, ask, fee = row["Bid"], row["Ask"], row["Fee rate"]
    if (
        not label
        or min(len(values), len(other)) < 20
        or not row["Open"]
        or None in (bid, ask, fee)
    ):
        return None
    age = (now - datetime.fromisoformat(row["Updated"])).total_seconds()
    if not (
        0 <= age <= 900
        and 0 < bid < ask < 1
        and ask - bid <= 0.050001
        and 0 <= fee <= 0.1
    ):
        return None
    lo = -math.inf if label[4] == "below" else int(label[1])
    hi = math.inf if label[4] == "higher" else int(label[3] or label[1])

    def hit(c):
        return lo <= math.floor((c if label[2] == "C" else c * 1.8 + 32) + 0.5) <= hi

    probs = [
        sum(hit(c + shift) for c in group) / len(group)
        for group in (values, other)
        for shift in (-1, 0, 1)
    ]
    options = []
    for side, cost, chances in [
        ("Yes", ask, probs),
        ("No", 1 - bid, [1 - p for p in probs]),
    ]:
        paid = cost + fee * cost * (1 - cost)
        options.append(
            {
                "Side": side,
                "Ask ¢": round(cost * 100, 2),
                "ECMWF %": round(chances[4] * 100, 1),
                "GFS %": round(chances[1] * 100, 1),
                "Gap (pt)": round((min(chances[1], chances[4]) - paid) * 100, 1),
                "Stress (pt)": round((min(chances) - paid) * 100, 1),
            }
        )
    return max(options, key=lambda item: item["Stress (pt)"])


def analyze(rows, models, other, now):
    cache = {}
    results = []
    for row in rows:
        code, day, kind = row["Station"], row["Day"], row["Kind"]
        if not code or code not in models:
            continue
        try:
            key = code, day, kind
            if key not in cache:
                model = models[code]
                today = now.astimezone(ZoneInfo(model["timezone"])).date().isoformat()
                if day <= today or model["timezone"] != other[code]["timezone"]:
                    continue
                cache[key] = samples(model, day, kind), samples(other[code], day, kind)
            result = score(row, *cache[key], now)
            if result:
                results.append({**row, **result})
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    return sorted(results, key=lambda r: -r["Stress (pt)"])


def check_book(row, fetch=get, clock=lambda: datetime.now(timezone.utc)):
    token = row["Tokens"][0 if row["Side"] == "Yes" else 1]
    book = fetch("https://clob.polymarket.com/book", token_id=token)
    now = clock().timestamp()
    ts = float(book["timestamp"]) / 1000
    if (
        book["asset_id"] != token
        or book["market"] != row["Condition"]
        or not 0 <= now - ts <= 60
    ):
        raise ValueError("Stale or mismatched book")
    offers = [
        (float(o["price"]), float(o["size"]))
        for o in book["asks"]
        if 0 < float(o["price"]) < 1 and 0 < float(o["size"]) < math.inf
    ]
    price = min(p for p, size in offers)
    return price, sum(size for p, size in offers if p == price), ts
