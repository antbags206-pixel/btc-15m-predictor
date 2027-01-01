"""Display-only BTC forecast. Never changes paper entry decisions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from zoneinfo import ZoneInfo

import streamlit as st
from platform_settlement_collector import (dt, now, floor_window, KALSHI, POLY,
                                           kalshi_reference, poly_reference)
from research_signal import get_json
from v2_data import CB, VENUES, coinbase_book, kraken_book, positive
from v2_tracker import load_rows
from v3 import report

PT = ZoneInfo("America/Los_Angeles")


def local(stamp):
    return stamp.astimezone(PT).strftime("%I:%M %p").lstrip("0")


def reference(venue, window):
    if venue == "Kalshi":
        data = get_json(KALSHI, {"series_ticker":"KXBTC15M","status":"open","limit":100})
        market = next(m for m in data["markets"] if dt(m["open_time"]) == window
                      and m["status"] == "active" and not m["result"])
        return kalshi_reference(market, window)["ref"]
    event = get_json(POLY + f"btc-updown-15m-{int(window.timestamp())}")
    return poly_reference(event, window)["ref"]


def opening_price(window):
    bars = get_json(CB + "/candles", {"granularity":60})
    return positive(next(b[3] for b in bars if int(b[0]) == int(window.timestamp())))


@st.cache_data(ttl=6, show_spinner=False)
def read_feeds(venue, window):
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {"Coinbase": pool.submit(coinbase_book, get_json, now),
                "Kraken": pool.submit(kraken_book, get_json, now),
                "target": pool.submit(reference, venue, window),
                "open": pool.submit(opening_price, window)}
        data = {}
        for name, job in jobs.items():
            try:
                data[name] = job.result()
            except Exception:
                continue
    return data


def forecast(data, rows, window, stamp):
    if floor_window(stamp) != window:
        return None
    target = data.get("target") or next((r["official_open"] for r in reversed(rows)
        if dt(r["window_start_utc"]) == window and r.get("official_open")), None)
    proxy = not target
    target = target or data.get("open")
    if not target:
        return None
    for name in ("Coinbase", "Kraken"):
        book = data.get(name)
        if not book:
            continue
        times = [book["received"], book.get("exchange_time") or book["received"]]
        if all(0 <= (stamp-dt(t)).total_seconds() < 20 for t in times):
            price = positive(book["mid"])
            # Both tracked markets settle equal prices on the UP side.
            return ("UP" if price >= target else "DOWN", price, target, proxy, name)
    return None


def card(call, window, stamp, venue):
    end = window + timedelta(minutes=15)
    seconds = max(0, int((end-stamp).total_seconds()))
    side, price, target, proxy, source = call
    color = "#61e6b4" if side == "UP" else "#ff958e"
    delta = price-target
    distance = f"${abs(delta):,.2f} " + ("above" if delta > 0 else "below") if delta else "At"
    label = "Coinbase open" if proxy else "Price to beat"
    st.html(f"""
    <section style="background:#101d30;color:#f4f8ff;border-radius:18px;padding:18px;font:15px/1.4 sans-serif">
      <div style="color:#c2cfe2;display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap">
        <b>BTC · 15 MIN</b><span>{seconds//60}:{seconds%60:02d} left</span></div>
      <div style="margin-top:16px">Prediction for {local(end)} PT</div>
      <div style="font-size:44px;font-weight:750;color:{color}">{side}</div>
      <div style="color:{color}">{distance} {"the opening price" if proxy else "the target"}</div>
      <div style="margin-top:16px;border-top:1px solid #35465b;padding-top:12px;display:flex;gap:12px;justify-content:space-between;flex-wrap:wrap">
        <div><small style="color:#c2cfe2">BTC now</small><br><b style="font-size:18px">${price:,.2f}</b></div>
        <div><small style="color:#c2cfe2">{label}</small><br><b style="font-size:18px">${target:,.2f}</b></div>
      </div>
    </section>""")
    if proxy:
        st.caption(f"{venue} target unavailable. Using the Coinbase opening price as an estimate.")
    st.caption(f"{source} price · Updated {stamp.astimezone(PT):%I:%M:%S %p} PT")
    st.caption("Paper only · Assumes the current leader holds. Updates every 10 seconds.")


@st.fragment(run_every="10s")
def render_live():
    venue = st.radio("Market", VENUES, horizontal=True, label_visibility="collapsed", key="live_market")
    window = floor_window(now())
    data = read_feeds(venue, window)
    try:
        rows = sorted((r for r in load_rows() if r["platform"] == venue), key=lambda r:r["observed_utc"])
    except (OSError, ValueError, KeyError, TypeError):
        rows = []
        st.caption("Saved history unavailable")
    stamp = now()
    call = forecast(data, rows, window, stamp)
    if call:
        card(call, window, stamp, venue)
    else:
        st.info("Refreshing BTC prices · Live prediction unavailable")
    st.markdown("**Recorded prediction · 5 min left**")
    current = floor_window(stamp)
    checks = [r for r in rows if r["checkpoint"] == 10 and r.get("cb_direction") in ("UP","DOWN")]
    locked = next((r for r in reversed(checks) if dt(r["window_start_utc"]) == current), None)
    due = current + timedelta(minutes=10)
    if locked:
        st.write(f"**{locked['cb_direction']}** at {local(dt(locked['observed_utc']))} PT · Locked for scoring")
    elif stamp < due:
        st.caption(f"Next recording at {local(due)} PT")
    else:
        st.caption("No saved prediction yet for this window.")
    settled = [r for r in checks if r["status"] == "completed" and r.get("official_outcome") in ("UP","DOWN")]
    if settled:
        wins = sum(r["cb_direction"] == r["official_outcome"] for r in settled)
        st.write(f"**{wins/len(settled):.1%} correct** · {wins} of {len(settled)} recorded calls")
        st.caption("Only the five-minute snapshot counts toward this score. Live updates are unscored.")
        with st.expander("Recent results"):
            for r in reversed(settled[-10:]):
                result = "Correct" if r["cb_direction"] == r["official_outcome"] else "Incorrect"
                st.write(f"{local(dt(r['target_utc']))} PT · {r['cb_direction']} · {result}")
    with st.expander("Paper trades and returns"):
        sample = [r for r in checks if r.get("v3", {}).get("forward_5m")]
        score = report(sample)[0]
        st.write(f"{score['Settled']} settled · Net {score['Net']} · ROI {score['ROI']}")
        st.caption("New five-minute calls with a usable quote only. Simulates 10 contracts with fees and slippage. Strict V3 entries are tracked separately in Research.")
