"""Forward-only weather experiment; never sends orders. Original paper ledger unchanged.

Freeze the first complete paired D-1 ensemble; price-only and calibrated
cohorts use the same snapshots and live ask constraints. Learn from actual
routine station METAR readings, not contract outcomes or revised forecasts.
"""
import json
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import weather_paper as paper
import weather_scan as wx

FILE = Path("weather_experiment.json")
VERSION = "weather-v1-d1-50-69"
MIN_DAYS = 14
LOOKBACK_DAYS = 42
MAX_DAYS = 28
MAX_BIAS = 2.0  # °C; fixed before evaluation
BAND = (0.50, 0.70)
COHORTS = ("price_only", "calibrated")
METAR = "https://aviationweather.gov/api/data/metar"


def initial():
    return dict(version=VERSION, started=None, updated=None, issues=0,
                snapshots={}, trades={k: [] for k in COHORTS},
                seen={k: {"compared": [], "eligible": []} for k in COHORTS})


def key(station, kind, day):
    return f"{station}|{kind}|{day}"


def prior_bias(snapshots, station, kind, day, asof):
    # Strictly past target days, verified before the new snapshot was captured.
    start = (date.fromisoformat(day) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    prior = sorted(
        (s for s in snapshots.values()
         if s["station"] == station and s["kind"] == kind
         and start <= s["day"] < day and s.get("observed") is not None
         and s.get("verified_at") and datetime.fromisoformat(s["verified_at"]) <= asof),
        key=lambda s: s["day"],
    )[-MAX_DAYS:]
    if len(prior) < MIN_DAYS:
        return len(prior), None

    def bias(model):
        result = median(s["observed"] - s[model + "_median"] for s in prior)
        return round(max(-MAX_BIAS, min(MAX_BIAS, result)), 3)
    return len(prior), [bias("gfs"), bias("ecmwf")]


def freeze(rows, models, other, stamp, snapshots):
    for row in rows:
        station, kind, day = row["Station"], row["Kind"], row["Day"]
        k = key(station, kind, day)
        if not station or kind not in ("High", "Low") or not day or k in snapshots:
            continue
        try:
            model, second = models[station], other[station]
            zone = model["timezone"]
            if second["timezone"] != zone:
                continue
            if date.fromisoformat(day) != stamp.astimezone(ZoneInfo(zone)).date() + timedelta(days=1):
                continue
            a, b = wx.samples(model, day, kind), wx.samples(second, day, kind)
            if min(len(a), len(b)) < 20:
                continue
            n, bias = prior_bias(snapshots, station, kind, day, stamp)
            snapshots[k] = dict(station=station, kind=kind, day=day, zone=zone,
                                captured=stamp.isoformat(), gfs=a, ecmwf=b,
                                gfs_median=median(a), ecmwf_median=median(b),
                                correction=bias, prior_days=n, observed=None)
        except (ValueError, TypeError, KeyError, IndexError, OSError):
            continue


def station_extreme(report, station, day, zone, kind, now):
    # Only routine METARs, not SPECIs or a modeled/reanalysis temperature.
    # Sparse/incomplete days never train the correction. Use local calendar day.
    values = {}
    for r in report:
        try:
            if r["icaoId"] != station or r["metarType"] != "METAR":
                continue
            at = datetime.fromtimestamp(float(r["obsTime"]), timezone.utc)
            local = at.astimezone(ZoneInfo(zone))
            temp = float(r["temp"])
            if local.date().isoformat() == day and at <= now and -100 < temp < 65:
                # Duplicate reports at an identical timestamp with conflicting
                # temperatures are ambiguous, so reject the entire day.
                if at in values and values[at] != temp:
                    return None
                values[at] = temp
        except (TypeError, KeyError, ValueError, OverflowError):
            continue
    hours = {t.astimezone(ZoneInfo(zone)).hour for t in values}
    times = sorted(values)
    if (len(hours) < 22 or 0 not in hours or 23 not in hours
            or any(b-a > timedelta(hours=2) for a,b in zip(times, times[1:]))):
        return None
    extreme = max if kind == "High" else min
    return extreme(values.values()), len(hours)


def verify(snapshots, now, fetch):
    # Group by station/day: one limited request for both high and low.
    pending = defaultdict(list)
    for snap in snapshots.values():
        if snap.get("verified_at") or snap.get("expired"):
            continue
        zone = ZoneInfo(snap["zone"])
        day = date.fromisoformat(snap["day"])
        end = datetime.combine(day + timedelta(days=1), time(), zone)
        # No day-of/future observations. Retry incomplete data within one day.
        age = now - end.astimezone(timezone.utc)
        if age > timedelta(hours=24):
            snap["expired"] = True
            snap.pop("gfs", None)
            snap.pop("ecmwf", None)
        elif age >= timedelta(hours=2):
            pending[(snap["station"], snap["day"], snap["zone"])].append(snap)
    keys = sorted(pending, key=lambda k: k[1])[:30]

    def check(k):
        station, day, zone = k
        try:
            if not re.fullmatch(r"[A-Z0-9]{4}", station):
                raise ValueError("invalid station")
            reports = fetch(METAR, ids=station, format="json", hours=48)
            if not isinstance(reports, list):
                raise ValueError("invalid METAR response")
            results = []
            for snap in pending[k]:
                v = station_extreme(reports, station, day, zone, snap["kind"], now)
                if v is not None:
                    results.append((snap, v))
            return results, 0
        except paper.ERRORS:
            return [], 1

    issues = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result, errors in pool.map(check, keys):
            issues += errors
            for snap, (observed, hours) in result:
                snap.update(observed=observed, observed_hours=hours, verified_at=now.isoformat())
                # The exact medians and pre-target correction remain for audit;
                # discard full member arrays only after the target has ended.
                snap.pop("gfs", None)
                snap.pop("ecmwf", None)
    return issues


def score_cohort(rows, snapshots, now, cohort):
    scored = []
    for row in rows:
        try:
            s = snapshots[key(row["Station"], row["Kind"], row["Day"])]
            if date.fromisoformat(s["day"]) != now.astimezone(ZoneInfo(s["zone"])).date() + timedelta(days=1):
                continue
            shifts = [0, 0] if cohort == "price_only" else s["correction"]
            if shifts is None:
                continue  # explicit warm-up; never mix fallback into calibrated cohort
            a = [p + shifts[0] for p in s["gfs"]]
            b = [p + shifts[1] for p in s["ecmwf"]]
            result = wx.score(row, a, b, now)
            if result:
                scored.append({**row, **result, "snapshot": s["captured"],
                               "bias_c": shifts, "prior_days": s["prior_days"],
                               "zone": s["zone"]})
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return sorted(scored, key=lambda r: -r["Stress (pt)"])


def screen(scored):
    # Candidate selection uses indicative asks; final entry rechecks fresh
    # order-book price, fee, size, gap and same band.
    return [r for r in scored if 5 <= r["Stress (pt)"]
            and BAND[0] <= r["Ask ¢"]/100 < BAND[1]]


def summary(trades):
    closed = [t for t in trades if t["status"] != "Open"]
    wins = sum(t["status"] == "Won" for t in closed)
    losses = sum(t["status"] == "Lost" for t in closed)
    cost = sum(t["cost"] for t in closed)
    pnl = sum(t["pnl"] for t in closed)
    return {"entries": len(trades), "settled": len(closed),
            "open": len(trades)-len(closed), "wins": wins, "losses": losses,
            "splits": len(closed)-wins-losses, "cost": cost, "net": pnl,
            "roi": pnl/cost if cost else None,
            "win_rate": wins/(wins+losses) if wins+losses else None,
            "open_cost": sum(t["cost"] for t in trades if t["status"] == "Open")}


def advance(data, source, fetch=wx.get, clock=paper.utc):
    if data["version"] != VERSION:
        raise ValueError("unknown experiment version")
    now = clock()
    data["started"] = data["started"] or now.isoformat()
    snapshots = data["snapshots"]
    issues = verify(snapshots, now, fetch)
    if source is not None:
        rows, gfs, ecmwf, stamp = source
        freeze(rows, gfs, ecmwf, stamp, snapshots)
    else:
        rows = []
        issues += 1
    for cohort in COHORTS:
        trades = data["trades"][cohort]
        if len({t["event"] for t in trades}) != len(trades):
            raise ValueError("duplicate events in experiment cohort")
        with ThreadPoolExecutor(max_workers=5) as pool:
            def resolve(t):
                try:
                    paper.settle(t, fetch, clock)
                    return 0
                except paper.ERRORS:
                    return 1
            issues += sum(pool.map(resolve, [t for t in trades
                         if t["status"] == "Open" and t["day"] <= now.date().isoformat()]))
            compared = score_cohort(rows, snapshots, clock(), cohort)
            eligible = screen(compared)
            for label, selected in (("compared", compared), ("eligible", eligible)):
                data["seen"][cohort][label] = sorted(
                    set(data["seen"][cohort][label]) | {r["Link"] for r in selected})
            picks = list(paper.candidates(eligible, trades))

            def enter(r):
                try:
                    trade = paper.fill(r, r["zone"], fetch, clock, price_band=BAND)
                    if trade:
                        trade.update(cohort=cohort, snapshot=r["snapshot"],
                                     bias_c=r["bias_c"], prior_days=r["prior_days"])
                    return trade, 0
                except paper.ERRORS:
                    return None, 1
            for trade, error in pool.map(enter, picks):
                issues += error
                if trade:
                    trades.append(trade)
    data.update(updated=clock().isoformat(), issues=issues)
    return data


def run(path=FILE, source=None, fetch=wx.get, clock=paper.utc):
    data = json.loads(path.read_text()) if path.exists() else initial()
    advance(data, source, fetch, clock)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)+"\n")
    tmp.replace(path)
    for k in COHORTS:
        print(k, summary(data["trades"][k]))
    print(f"Calibration snapshots: {len(data['snapshots'])}; skipped checks: {data['issues']}")
    return data


def main():
    # Use the original scanner exactly once for both ledgers. Original
    # entries/settlements keep their old logic and continue independently.
    source = None
    def original_scan():
        nonlocal source
        source = paper.raw_scan()
        rows, a, b, stamp = source
        return wx.analyze(rows, a, b, stamp), a
    failed = False
    try:
        paper.run(scanner=original_scan)
    except Exception as exc:
        failed = True
        print(f"::error::Original scan: {type(exc).__name__}: {exc}")
    try:
        run(source=source)
    except Exception as exc:
        failed = True
        print(f"::error::Experiment: {type(exc).__name__}: {exc}")
    if failed:
        raise RuntimeError("Weather run incomplete; saved valid results where possible")


if __name__ == "__main__":
    main()
