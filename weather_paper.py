"""Forward-only simulation. No wallet, credentials, orders or balance."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import weather_scan as wx

FILE = Path("weather_paper.json")
SIZE = 10
ERRORS = (
    wx.requests.RequestException,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    OSError,
)


def utc():
    return datetime.now(timezone.utc)


def fill(row, zone, fetch=wx.get, clock=utc, price_band=None):
    def book(url, **params):
        data = fetch(url, **params)
        if not 0 < float(data["min_order_size"]) <= SIZE:
            raise ValueError("unsupported minimum")
        return data

    price, available, ts = wx.check_book(row, book, clock)
    now = clock()
    age = (now - datetime.fromisoformat(row["Updated"])).total_seconds()
    if (
        available < SIZE
        or (price_band is not None and not price_band[0] <= price < price_band[1])
        or not 0 <= age <= 900
        or now.astimezone(ZoneInfo(zone)).date().isoformat() >= row["Day"]
    ):
        return None
    fee_rate = row["Fee rate"]
    old = row["Ask ¢"] / 100

    def cost(p):
        return p + fee_rate * p * (1 - p)

    gap = row["Stress (pt)"] + 100 * (cost(old) - cost(price))
    if gap < 5:
        return None
    p = Decimal(str(price))
    fee = (SIZE * Decimal(str(fee_rate)) * p * (1 - p)).quantize(
        Decimal("0.00001"), rounding=ROUND_HALF_UP
    )
    city = re.search(r"temperature in (.+) on ", row["Event"], re.I)
    return dict(
        event=row["Link"],
        city=city[1] if city else row["Station"],
        station=row["Station"],
        day=row["Day"],
        kind=row["Kind"],
        outcome=row["Outcome"],
        side=row["Side"],
        market=row["ID"],
        condition=row["Condition"],
        token=row["Tokens"][int(row["Side"] == "No")],
        entered=now.isoformat(),
        quote=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
        shares=SIZE,
        available=available,
        price=price,
        fee=float(fee),
        cost=float(SIZE * p + fee),
        gfs=row["GFS %"],
        ecmwf=row["ECMWF %"],
        stress=round(gap, 3),
        status="Open",
        pnl=None,
    )


def settle(t, fetch=wx.get, clock=utc):
    if t["status"] != "Open":
        return
    data = fetch("https://clob.polymarket.com/markets/" + t["condition"])
    if data["condition_id"] != t["condition"]:
        raise ValueError("wrong market")
    if data["closed"] is not True:
        return
    tokens = data["tokens"]
    if len(tokens) != 2 or {r["outcome"] for r in tokens} != {"Yes", "No"}:
        raise ValueError("unexpected outcomes")
    own = next(
        (
            r
            for r in tokens
            if r["token_id"] == t["token"] and r["outcome"] == t["side"]
        ),
        None,
    )
    if own is None:
        raise ValueError("wrong token")
    prices = sorted(float(r["price"]) for r in tokens)
    if prices == [0, 1] and all(
        r["winner"] is (float(r["price"]) == 1) for r in tokens
    ):
        status = "Won" if own["winner"] else "Lost"
    elif prices == [0.5, 0.5] and all(r["winner"] is True for r in tokens):
        status = "Split"
    else:
        raise ValueError("no confirmed payout")
    payout = Decimal(str(own["price"])) * t["shares"]
    t.update(
        status=status,
        payout=float(payout),
        pnl=float(payout - Decimal(str(t["cost"]))),
        checked=clock().isoformat(),
    )


def candidates(scored, trades):
    seen = {t["event"] for t in trades}
    for row in scored:
        if row["Stress (pt)"] >= 5 and row["Link"] not in seen:
            seen.add(row["Link"])
            yield row


def raw_scan():
    rows = wx.discover()
    ids = {r["Station"] for r in rows if r["Station"]}
    loc = wx.stations()
    a = wx.forecasts(ids, loc, "gfs_seamless")
    b = wx.forecasts(ids, loc, "ecmwf_ifs025")
    if not a.keys() & b.keys():
        raise ValueError("No paired station forecasts")
    print(
        f"{len(rows)} markets. Paired forecasts at {len(a.keys() & b.keys())}/{len(ids)} stations."
    )
    return rows, a, b, utc()


def scan():
    rows, a, b, stamp = raw_scan()
    return wx.analyze(rows, a, b, stamp), a


def run(path=FILE, scanner=scan, fetch=wx.get, clock=utc):
    trades = json.loads(path.read_text())["trades"]
    if len({t["event"] for t in trades}) != len(trades):
        raise ValueError("duplicate events in saved data")
    problems = []

    def guarded(fn, item):
        try:
            return fn(item)
        except ERRORS as exc:
            print(f"::warning::{fn.__name__} skipped ({type(exc).__name__})")
            problems.append(fn.__name__)

    def resolve(t):
        settle(t, fetch, clock)

    with ThreadPoolExecutor(max_workers=5) as pool:
        pending = [
            t
            for t in trades
            if t["status"] == "Open" and t["day"] <= clock().date().isoformat()
        ]
        list(pool.map(lambda t: guarded(resolve, t), pending))
        try:
            scored, models = scanner()
        except ERRORS as exc:
            print(f"::warning::Weather scan failed ({type(exc).__name__})")
            problems.append("scan")
            scored, models = [], {}
        picks = list(candidates(scored, trades))

        def enter(row):
            return fill(row, models[row["Station"]]["timezone"], fetch, clock)

        new = [t for t in pool.map(lambda row: guarded(enter, row), picks) if t]
        trades.extend(new)
    print(f"{len(picks)} candidates. {len(new)} new paper trades. {len(trades)} total.")
    failed = (
        "scan" in problems
        or (picks and problems.count("enter") == len(picks))
        or (pending and problems.count("resolve") == len(pending))
    )
    data = dict(updated=clock().isoformat(), issues=len(problems), trades=trades)
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )
    temp.replace(path)
    if failed:
        raise RuntimeError("Incomplete weather run. Saved valid results for retry.")


if __name__ == "__main__":
    run()
