"""Research only. Compare a damped move from the previous three-venue median."""
import csv
import math
from collections import defaultdict
from datetime import datetime
from statistics import median

SOURCES = {"coinbase", "kraken", "binance_us"}


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("UTC offset required")
    return dt.timestamp()


def forecast(start, created, quotes):
    """Require exactly one valid quote per venue from the preceding slot."""
    if len(quotes) != 3 or {q["source"] for q in quotes} != SOURCES:
        return None
    mids = []
    for q in quotes:
        bid, ask = float(q["bid_usd"]), float(q["ask_usd"])
        observed = timestamp(q["observed_utc"])
        if (q["status"] != "ok" or q["pair"] != "BTC/USD"
                or not 0 < bid <= ask < math.inf
                or not 240 <= created - observed <= 360
                or observed // 300 != created // 300 - 1):
            return None
        mids.append((bid + ask) / 2)
    return round(start + 0.25 * (start - median(mids)), 2)


def compare(predictions, snapshots):
    slots = defaultdict(list)
    for q in snapshots:
        slots[timestamp(q["slot_utc"]) // 300].append(q)
    for row in predictions:
        if row["status"] != "completed":
            continue
        created = timestamp(row["created_utc"])
        start = float(row["starting_price"])
        try:
            candidate = forecast(start, created, slots.get(created // 300 - 1, []))
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if candidate is None:
            continue
        actual = float(row["actual_price"])
        original = float(row["predicted_price"])
        if all(0 < p < math.inf for p in (start, candidate, original, actual)):
            yield created, start, original, candidate, actual


def report(data, independent=False):
    selected = []
    for row in sorted(data):
        if independent and selected and row[0] < selected[-1][0] + 900:
            continue
        selected.append(row)
    print("Non-overlapping" if independent else "Matched", len(selected))
    if not selected:
        return
    for i, label in enumerate(("No change", "Original", "Three exchanges"), 1):
        error = sum(abs(r[i] - r[4]) for r in selected) / len(selected)
        hits = sum((r[i]-r[1]) * (r[4]-r[1]) > 0 or r[i] == r[1] == r[4]
                   for r in selected)
        print(label, f"MAE USD {error:.2f}", f"{hits}/{len(selected)} correct" if i > 1 else "")


if __name__ == "__main__":
    with open("predictions.csv", newline="") as p, open("exchange_snapshots.csv", newline="") as q:
        completed = [r for r in csv.DictReader(p) if r["status"] == "completed"]
        data = list(compare(completed, csv.DictReader(q)))
    print("Completed", len(completed), "Skipped", len(completed) - len(data))
    cutoff = timestamp("2026-12-25T00:00:00+00:00")
    for label, sample in [("Exploratory", [r for r in data if r[0] < cutoff]),
                          ("Forward test from Dec 25 UTC", [r for r in data if r[0] >= cutoff])]:
        print(label)
        report(sample)
        report(sample, independent=True)
