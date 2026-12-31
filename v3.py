"""Forward-only BTC leader experiments. No order submission or retrospective calls."""
import math
import statistics
from datetime import datetime


def assess(row, raw, checkpoint, previous):
    out = dict(version=1, entry=False, candidate=False, reasons=[])
    reasons = out["reasons"]
    f = row.get("features")
    side = row.get("cb_direction")
    if not f or side not in ("UP", "DOWN") or f["candle_age_min"] != 0:
        reasons.append("Missing fresh inputs or tied lead")
        return out
    sign = 1 if side == "UP" else -1
    end = int(checkpoint.timestamp())
    prices = {int(c[0]): float(c[4]) for c in raw if int(c[0]) < end}
    closes = [prices[end - i * 60] for i in range(31, 0, -1)]
    sigma = statistics.pstdev(b-a for a, b in zip(closes, closes[1:]))
    if not sigma > 0 or not all(math.isfinite(x) and x > 0 for x in closes):
        raise ValueError("Invalid price history")
    last = closes[-1]
    lead = sign * (last - row["official_open"]) / sigma
    trend = sign * (last - statistics.mean(closes[-20:]))
    prior = max((x for x in previous if x["platform"] == row["platform"]
                 and x["window_start_utc"] == row["window_start_utc"]
                 and x["checkpoint"] < row["checkpoint"] and x.get("features")),
                key=lambda x: x["checkpoint"], default=None)
    warnings = []
    if prior:
        if prior["cb_direction"] != side:
            warnings.append("Lead flipped")
        elif abs(row["market_data"]["coinbase"]["mid"] - row["official_open"]) < abs(
                prior["market_data"]["coinbase"]["mid"] - row["official_open"]):
            warnings.append("Lead shrinking")
    if row["kr_direction"] != side:
        warnings.append("Kraken disagrees")
    if trend <= 0 or sign * f["momentum5"] <= 0:
        warnings.append("Trend conflict")
    if sign * f["trade_pressure"] <= 0:
        warnings.append("Opposing or flat trade flow")
    if min(sign * f["cb_depth"], sign * f["kr_depth"]) <= 0:
        warnings.append("Order books lack support")
    out.update(side=side, strength=lead, warnings=warnings, prior=bool(prior))
    reasons.extend(warnings)
    if lead < 2:
        reasons.append("Closed lead below 2σ")
    cost = row["costs"].get(side)
    if not cost or not 0 < cost["ask"] <= cost["unit_cost"] < 1:
        reasons.append("No eligible quote, size or fee")
        return out
    out.update(ask=cost["ask"], unit=cost["unit_cost"], shares=cost["shares"])
    if cost["ask"] > .86:
        reasons.append("Ask above 86¢")
    out["candidate"] = not reasons
    p = row.get("probability")
    if p is None or not 0 < p < 1:
        reasons.append("No validated estimate")
    else:
        confidence = p if sign == 1 else 1-p
        edge = round(confidence-cost["unit_cost"], 10)
        out.update(confidence=confidence, edge=edge)
        if confidence < .70:
            reasons.append("Confidence below 70%")
        if edge < .05:
            reasons.append("Net edge below 5¢")
    out["entry"] = not reasons
    # Freeze comparison arms before settlement. These never authorize an entry.
    score = (2 * int(trend > 0) + int(sign*f["momentum5"] > 0)
             + int(sign*f["trade_pressure"] > 0) + int(sign*f["cb_depth"] > 0)
             + int(sign*f["kr_depth"] > 0))
    out["trial31"] = dict(score=score, relaxed=(score >= 4 and row["kr_direction"] == side
                           and "Lead flipped" not in warnings and cost["ask"] <= .86),
                           fee=cost.get("fee_total", 0))
    return out


def fresh(row, now):
    if not row or row["status"] != "pending" or now >= datetime.fromisoformat(row["target_utc"]):
        return False
    side = row["v3"].get("side")
    quote = (row.get("quotes") or {}).get(side) or {}
    stamps = [row["observed_utc"], quote.get("received")]
    if quote.get("exchange_time"):
        stamps.append(quote["exchange_time"])
    return all(t and 0 <= (now-datetime.fromisoformat(t.replace("Z","+00:00"))).total_seconds() < 20
               for t in stamps)


def report(rows):
    # Each group is a separate simulation. Never add overlapping strategies together.
    groups = {"All priced leaders": [], "Filters only": [], "V3 paper": []}
    for row in rows:
        v = row.get("v3", {})
        if (row["status"] != "completed" or row.get("official_outcome") not in ("UP","DOWN")
                or "unit" not in v):
            continue
        result = (v["side"] == row["official_outcome"], v["unit"], v["shares"])
        groups["All priced leaders"].append(result)
        if v["candidate"]:
            groups["Filters only"].append(result)
        if v["entry"]:
            groups["V3 paper"].append(result)
        band = "≤70¢" if v["ask"] <= .70 else "70–80¢" if v["ask"] <= .80 else "80–86¢" if v["ask"] <= .86 else ">86¢"
        groups.setdefault("Ask " + band, []).append(result)
        groups.setdefault("Warning" if v["warnings"] else "No warning", []).append(result)
    data = []
    for name, items in groups.items():
        cost = sum(price*n for _,price,n in items)
        net = sum((hit-price)*n for hit,price,n in items)
        data.append({"Group":name, "Settled":len(items),
                     "Win rate":f"{sum(r[0] for r in items)/len(items):.1%}" if items else "—",
                     "Net":f"${net:+.2f}" if items else "—",
                     "ROI":f"{net/cost:+.1%}" if cost else "—"})
    return data


def trials(rows):
    groups = {name: [] for name in ("A · Strict", "B · 1σ", "B · 1.5σ", "B · 2σ",
                                    "C · 5m leader", "D · 2m leader")}
    for r in sorted(rows, key=lambda x:x["target_utc"]):
        v = r.get("v3", {})
        trial = v.get("trial31")
        if not trial or r["status"] != "completed" or r.get("official_outcome") not in ("UP","DOWN"):
            continue
        item = ((int(v["side"] == r["official_outcome"])-v["unit"])*v["shares"],
                v["unit"]*v["shares"], trial["fee"])
        groups["C · 5m leader" if r["checkpoint"]==10 else "D · 2m leader"].append(item)
        if v["entry"]:
            groups["A · Strict"].append(item)
        for level in (1,1.5,2):
            if trial["relaxed"] and v["strength"] >= level:
                groups[f"B · {level}σ"].append(item)
    result = []
    for name, items in groups.items():
        net = cost = fees = peak = draw = losses = streak = wins = 0
        for pnl, paid, fee in items:
            net += pnl
            cost += paid
            fees += fee
            peak = max(peak, net)
            draw = max(draw, peak-net)
            wins += pnl > 0
            losses = losses+1 if pnl < 0 else 0
            streak = max(streak, losses)
        result.append({"Test":name, "N":len(items), "Net $":round(net,2),
                       "Win":f"{wins/len(items):.0%}" if items else "—",
                       "ROI":f"{net/cost:.1%}" if cost else "—", "Fees $":round(fees,2),
                       "Max drawdown $":round(draw,2), "Loss streak":streak})
    return result
