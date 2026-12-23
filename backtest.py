"""Research-only Coinbase BTC/USD quarter-hour forecast backtest.
No orders or contract settlement claims. All input candles are closed before
the forecast timestamp. Raw candles remain in a local cache, not in Git.
"""
from __future__ import annotations
import argparse
import concurrent.futures
import csv
import hashlib
import json
import math
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

URL = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
FIELDS = ["bucket_start", "low", "high", "open", "close", "volume"]
MINUTE = 60
HORIZON = 15
LOOKBACK = 60
MOMENTUM_MULT = sum(0.9**i for i in range(1, 16)) / 5


def fetch_range(start: int, end: int, cache: Path) -> list:
    p = cache / f"{start}_{end}.json"
    if p.exists():
        return json.loads(p.read_text())
    query = urlencode({"granularity": 60, "start": pd.Timestamp(start, unit="s", tz="UTC").isoformat(),
                       "end": pd.Timestamp(end, unit="s", tz="UTC").isoformat()})
    for attempt in range(5):
        try:
            req = Request(f"{URL}?{query}", headers={"User-Agent": "BTC-Research-Backtest/1.0"})
            with urlopen(req, timeout=25) as response:
                data = json.load(response)
            if not isinstance(data, list):
                raise ValueError("Unexpected candle response")
            filtered = [row for row in data if len(row) == 6 and start <= int(row[0]) < end]
            p.write_text(json.dumps(filtered, separators=(",", ":")))
            return filtered
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def get_candles(start: pd.Timestamp, end: pd.Timestamp, cache: Path, workers: int) -> pd.DataFrame:
    cache.mkdir(parents=True, exist_ok=True)
    lo, hi = int(start.timestamp()), int(end.timestamp())
    step = 299 * MINUTE  # allow for inclusive API end
    ranges = [(a, min(a + step, hi)) for a in range(lo, hi, step)]
    all_rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fetch_range, a, b, cache) for a, b in ranges]
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            all_rows.extend(future.result())
            if i % 25 == 0 or i == len(futures):
                print(f"Fetched {i}/{len(futures)} candle chunks", flush=True)
    x = pd.DataFrame(all_rows, columns=FIELDS).sort_values("bucket_start")
    if x.empty:
        raise ValueError("No candles returned")
    # Differing duplicate bars are a data issue rather than a reason to pick arbitrarily.
    duplicate = x[x.duplicated("bucket_start", keep=False)]
    if not duplicate.empty and (duplicate.groupby("bucket_start")["close"].nunique() > 1).any():
        raise ValueError("Conflicting duplicate candle prices")
    x = x.drop_duplicates("bucket_start").set_index("bucket_start")
    x.index = pd.to_datetime(x.index, unit="s", utc=True) + pd.Timedelta(minutes=1)
    expected = pd.date_range(start + pd.Timedelta(minutes=1), end, freq="min")
    x = x.reindex(expected).astype(float)
    invalid = (x[["low", "high", "open", "close"]] <= 0).any(axis=1) | (x["volume"] < 0)
    x.loc[invalid, :] = np.nan
    return x


def construct_examples(candles: pd.DataFrame) -> pd.DataFrame:
    # Index labels are candle END times, not opens. The price at t is the close
    # of [t-1min,t). No data from [t,t+15min) enters predictors at t.
    p = candles["close"]
    lp = np.log(p)
    one = lp.diff()
    vol = candles["volume"]
    x = pd.DataFrame(index=p.index)
    x["start_price"] = p
    for k in (1, 3, 5, 10, 15, 30, 60):
        x[f"ret_{k}"] = lp - lp.shift(k)
    x["volatility_15"] = one.rolling(15).std()
    x["volatility_60"] = one.rolling(60).std()
    x["distance_ma15"] = lp - lp.rolling(15).mean()
    x["distance_ma60"] = lp - lp.rolling(60).mean()
    x["volume_ratio"] = np.log((vol.rolling(5).mean() + 1e-9) / (vol.rolling(60).mean() + 1e-9))
    x["range_15"] = np.log(candles["high"].rolling(15).max() / candles["low"].rolling(15).min())
    x["actual_price"] = p.shift(-HORIZON)
    x["target"] = lp.shift(-HORIZON) - lp
    # Require 61 consecutive known historical candles and all 15 target candles.
    valid = candles.notna().all(axis=1).astype(int)
    historical = valid.rolling(LOOKBACK+1).sum().eq(LOOKBACK+1)
    future = valid.rolling(HORIZON).sum().shift(-HORIZON).eq(HORIZON)
    quarter = (x.index.minute % HORIZON == 0) & (x.index.second == 0)
    return x.loc[historical & future & quarter].replace([np.inf, -np.inf], np.nan).dropna()


def metric(frame: pd.DataFrame, prediction: np.ndarray, direction: np.ndarray | None = None) -> dict:
    actual = frame["target"].to_numpy()
    nominal = frame["start_price"].to_numpy() * np.exp(prediction)
    realized = frame["actual_price"].to_numpy()
    directions = np.sign(prediction) if direction is None else direction
    hit = directions == np.sign(actual)
    return {"n": len(frame), "direction_accuracy": float(hit.mean()), "mae_usd": float(np.mean(abs(nominal-realized))),
            "mae_bps": float(np.mean(abs(nominal-realized)/frame["start_price"].to_numpy())*10000),
            "flat_calls": int((directions == 0).sum())}


def run_models(frame: pd.DataFrame) -> dict:
    # Fixed chronology: oldest half trains; next quarter compares candidates;
    # newest quarter remains unused until final evaluation.
    a, b = len(frame)//2, len(frame)*3//4
    train, validation, test = frame.iloc[:a], frame.iloc[a:b], frame.iloc[b:]
    assert train.index.max() + pd.Timedelta(minutes=HORIZON) <= validation.index.min()
    assert validation.index.max() + pd.Timedelta(minutes=HORIZON) <= test.index.min()
    cols = [c for c in frame.columns if c not in ("start_price","actual_price","target")]
    # Freeze all model choices regardless of holdout results.
    ridge = make_pipeline(StandardScaler(), Ridge(alpha=100))
    ridge.fit(train[cols], 10000*train["target"])
    nonflat = train["target"] != 0
    logit = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=1000))
    logit.fit(train.loc[nonflat, cols], (train.loc[nonflat, "target"] > 0).astype(int))
    majority = 1 if (train["target"] > 0).sum() >= (train["target"] < 0).sum() else -1
    def evaluate(f):
        n=len(f)
        c = f["ret_5"].to_numpy()
        current = c * MOMENTUM_MULT
        pred = {
            "No change": (np.zeros(n), None),
            "Train-majority direction": (np.zeros(n), np.full(n, majority)),
            "Current damped momentum": (current, None),
            "5-minute momentum": (c, None),
            "15-minute momentum": (f["ret_15"].to_numpy(), None),
            "5-minute reversal": (-c, None),
            "Damped reversal": (-current, None),
            "MA15 mean reversion": (-0.5*f["distance_ma15"].to_numpy(), None),
            "Ridge return": (ridge.predict(f[cols])/10000, None),
        }
        out={name:metric(f,y,d) for name,(y,d) in pred.items()}
        probs=logit.predict_proba(f[cols])[:,1]
        # Logistic is direction-only; no price forecast.
        acc=float((np.where(probs>=.5, 1, -1)==np.sign(f["target"].to_numpy())).mean())
        out["Logistic direction"]={"n":n,"direction_accuracy":acc,"mae_usd":None,"mae_bps":None,"flat_calls":0}
        return out
    vm=evaluate(validation)
    price_names=[k for k,v in vm.items() if v["mae_bps"] is not None and k!="Train-majority direction"]
    directional_names=[k for k in vm if k!="No change"]
    winner_price=min(price_names,key=lambda k:vm[k]["mae_bps"])
    winner_dir=max(directional_names,key=lambda k:vm[k]["direction_accuracy"])
    tm=evaluate(test)
    return {"splits":{name:{"n":len(f),"from":f.index.min().isoformat(),"through":f.index.max().isoformat()} for name,f in (("train",train),("validation",validation),("test",test))},
            "train_majority_direction":"UP" if majority==1 else "DOWN",
            "selected_on_validation":{"price":winner_price,"direction":winner_dir},
            "validation":vm,"holdout":tm}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",required=True)
    parser.add_argument("--end",required=True,help="exclusive latest candle start")
    parser.add_argument("--cache",type=Path,default=Path(".btc_candle_cache"))
    parser.add_argument("--output",type=Path,default=Path("backtest_results.json"))
    parser.add_argument("--workers",type=int,default=3,choices=range(1,5))
    args=parser.parse_args()
    start,end=[pd.Timestamp(v,tz="UTC") for v in (args.start,args.end)]
    if end <= start or end>pd.Timestamp.now(tz="UTC").floor("min"):
        raise ValueError("Use a completed historical interval")
    bars=get_candles(start,end,args.cache,args.workers)
    examples=construct_examples(bars)
    if len(examples)<200:
        raise ValueError("Not enough contiguous quarter-hour examples")
    result=run_models(examples)
    result["dataset"]={"source":"Coinbase Exchange BTC-USD, one-minute OHLCV","start":start.isoformat(),"end":end.isoformat(),
                       "expected_minutes":len(bars),"available_minutes":int(bars.notna().all(axis=1).sum()),
                       "eligible_examples":len(examples),"data_sha256":hashlib.sha256(bars.to_csv().encode()).hexdigest(),
                       "method":"Close-to-close on actual quarter-hour UTC boundaries; no future candles in features; no platform settlements, spreads, fees, or trade P&L."}
    args.output.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result,indent=2))
if __name__=="__main__":
    main()
