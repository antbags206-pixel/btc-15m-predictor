# BTC research: quarter-hour forecasts

## Initial historical experiment (2026-12-23)
Source: [Coinbase Exchange candles](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles). From Nov 8 to Dec 23, UTC (end exclusive for candle starts), downloaded 64,672 of 64,800 expected one-minute candles. No raw exchange data is committed.

4,302 non-overlapping, contiguous quarter-hour examples; 2,151 training, 1,075 validation, 1,076 untouched chronological holdout. Forecasts use only closed candles as of the quarter-hour decision; target is the close 15 minutes later. This is an exchange-price proxy, not a Kalshi or Polymarket settlement simulation.

| Model | Holdout direction accuracy | Mean absolute price error |
|---|---:|---:|
| No change (price baseline) | No directional call | $100.01 |
| Training-majority direction (DOWN) | 51.67% | N/A |
| Current damped momentum | 50.19% | $130.82 |
| Validation-selected mean reversion | 50.28% | $103.07 |
| Ridge return | 48.61% | $100.69 |
| Validation-selected logistic direction | 51.67% | N/A |

Validation picked moving-average mean reversion for price error and logistic regression for direction; neither beat the relevant simple holdout baseline. The current model also fails the price baseline. Do not replace it based on this experiment, infer a profitable edge, or tune using the holdout. Collect fresh unseen samples for any further research. No betting, fees, or simulated profitability.

Run:
```sh
python -m pip install -r requirements-research.txt
python backtest.py --start 2026-11-08 --end 2026-12-23 --output backtest_results.json
python -m unittest -v test_backtest test_quarter_hour_collector
```
The cached candles remain local; the result JSON includes the data hash for audit.

## Separate live quarter-hour research ledger

The optional collector records actual observation timestamps, the current UTC quarter-hour window, its next boundary, remaining time, boundary reference price, and current no-change leader vs. damped momentum forecast. When the target candle closes, it scores both against the Coinbase minute close. Overdue or missing windows are never invented; a late run with less than a minute remaining records no forecast. Missing outcomes are retried independently. This is a proxy, not exchange-market contract settlement. Existing live 15-minute predictions and Streamlit dashboard remain unchanged.

An offset schedule (minutes 2,7,...57) is an experiment to reduce scheduling contention, not a guarantee of five-minute runs. See [GitHub scheduling limitations](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows). New collector failures do not block the existing ledger.