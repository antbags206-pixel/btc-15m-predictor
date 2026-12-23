# Dashboard probability / price research panel

**Experimental and paper-only.** The dashboard does not trade, store credentials, or send orders. Historical model estimates are not proven to outperform actual contract prices; the displayed model-minus-ask difference excludes fees, fill uncertainty, liquidity and other costs. The thresholds are adjustable illustrative research filters, not a validated recommendation.

## Controls
- Select Kalshi or Polymarket. Current official opening references are retrieved from the two platforms; the model uses the most recent completed Coinbase minute and time remaining.
- The two cards show model-estimated UP/DOWN probabilities and available best ask quotes. The research filter requires the current Coinbase leader to agree, minimum estimated probability (initially 70%), and a probability-minus-ask gap (initially 5 percentage points). These default choices have not been backtested against historical quotes. No signal if quote/data is absent, stale or outside the training feature range.
- A same-window reversal warning triggers if the previously watched side loses the current spot lead or the paper watch flips. Weakening means the watch no longer satisfies the selected filter. History of the last warning stays visible for this session/window. The warning resets on a new window or changed settings. Refresh runs while the Streamlit session is active; it does not deliver background phone notifications.

## Training / holdout
Dec 2–23 UTC, 2026. 1,992 Kalshi and 1,755 current-rule Polymarket markets, with 52,162 minute-level observations. Multiple observations from a single window are correlated; chronological splitting was by whole windows. 495 Kalshi and 493 Polymarket unique windows were held out. A normalized lead/time logistic model was selected on the validation set independently per platform. Overall directional accuracy across held-out repeated observations was about 77%, essentially identical to the naive current-leader rule. At 13, 10, 5, 2 minutes remaining, performance differed greatly; the model coefficients and metrics including calibration bins are in signal_model.json. Probability outputs are capped at 1–99%; inputs outside the training quantile range are suppressed. Historical official opening thresholds were retrieved after resolution, so the original publication time is not verified. No historical point-in-time quote dataset or profitability experiment was included.

Run with existing research requirements:
```sh
python train_signal_model.py --start 2026-12-02 --end 2026-12-23 --output signal_model.json
python -m unittest -v test_research_signal
streamlit run app.py
```

The raw historical records are cached locally and not committed. The dashboard queries a bounded Coinbase candle time range to avoid stale default candle responses, checks exact closed minute timing, and uses public read-only platform calls. See [Coinbase candles](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles), [Kalshi market data](https://docs.kalshi.com/api-reference/market/get-markets), [Polymarket order book](https://docs.polymarket.com/api-reference/market-data/get-order-book) and [Streamlit fragments](https://docs.streamlit.io/develop/api-reference/execution-flow/st.fragment).