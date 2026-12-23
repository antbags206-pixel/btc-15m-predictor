# Settlement and lead/volatility research (2026-12-23)

**Read-only research.** No market orders, credentials, execution or profit simulation. The dashboard and existing prediction ledgers are unchanged.

We retrieved 30 days of public market records (Nov 23–Dec 23, UTC) from [Kalshi Get Markets](https://docs.kalshi.com/api-reference/market/get-markets) and [Polymarket Gamma](https://docs.polymarket.com/market-data/discover-markets). Kalshi resolves against the [CF Benchmarks 60-second average](https://help.kalshi.com/en/articles/13823838-crypto-markets); the included Polymarket markets use the Chainlink BTC/USD 60-second TWAP. We verified the market window, rules, settled outcome, official opening reference and final value. Polymarket markets missing a confirmed TWAP rule or metadata/outcome were excluded. No raw market payloads are committed.

- 2,848 validated Kalshi and 1,755 validated Polymarket markets.
- 1,739 matched windows; the two actual outcomes agreed 99.48% of the time across this overlap.
- 9,154 decision observations using closed Coinbase 5-minute candles. Decision times are +5 and +10 minutes into each market.
- Split by whole windows: first half trains, next quarter validates, final quarter evaluates. Separate models by platform and time remaining. Opening thresholds are from historical settled metadata; publication timing at historical decision time is unverified, so results remain research estimates.

## Unseen holdout
Leader = whether the available Coinbase candle close is above the platform's official opening threshold.

| Platform | Minutes remaining | N | Leader accuracy | Validation-selected volatility model accuracy | Lead-only Brier | Selected model Brier |
|---|---:|---:|---:|---:|---:|---:|
| Kalshi | 10 | 699 | 71.82% | 71.96% | 0.19753 | 0.19111 |
| Kalshi | 5 | 699 | 81.69% | 80.97% | 0.13467 | 0.13009 |
| Polymarket | 10 | 705 | 72.06% | 72.06% | 0.20743 | 0.18926 |
| Polymarket | 5 | 705 | 81.70% | 81.28% | 0.15723 | 0.13202 |

Lower Brier is better. The selected logistic models modestly improved probability scores over lead-only logistic, but did not consistently improve hard direction accuracy over the current leader. The historical Coinbase closing-price proxy agreed with actual outcomes about 94–95% on these held-out windows. The 5-minute accuracy lift is largely explained by partial observation of the same 15-minute period. The market may already price this information; **no profitable edge is established**. No quotes, fees, fills, or P&L were evaluated.

The separate live platform ledger records the actual opening references before expiry, the spot snapshot, remaining time and closed-bar volatility, and the official outcome later. It skips unavailable/inconsistent market definitions, never fabricates missing forecasts, excludes revised opening references from scoring, and does not publish live trade recommendations. No new forecasting model is activated. The historical public opening value is confirmed to be available during one tested active market for each platform, but real scheduled runs and further observed coverage must be verified.

Run:
```sh
python -m pip install -r requirements-research.txt
python settlement_backtest.py --start 2026-11-23 --end 2026-12-23 --output settlement_results.json
python -m unittest -v test_settlement_backtest test_platform_settlement
```

Metrics and dataset counts are retained in the accompanying JSON, not the original data.