# Weather forward experiment (v1)

Research only. No real orders, funding, credentials or live trading.

The existing hourly `weather_paper.json` control keeps its existing scan,
entry, fee and official-settlement logic. The same hourly scan additionally
feeds an independent `weather_experiment.json` ledger; historical entries
are not copied, rewritten, or backfilled.

## Frozen protocol (chosen before collecting results)

- Two cohorts, each one hypothetical 10-share entry per unique market event.
  The raw price-filter cohort uses unadjusted forecasts. The corrected
  price-filter cohort uses the same forecast data but an independently learned
  airport-station bias. Cohorts can overlap and must never be pooled.
- Use only the first available complete paired GFS and ECMWF ensemble snapshot
  on the day before the target station-local calendar day, with at least 20
  members per model. Store the paired high/low extrema as received and do not
  replace them with later forecasts.
- The existing ±1°C stress screen and minimum five-point net gap still apply.
  Indicative and executable ask both must be at least $0.50 and less than $0.70.
  Require a matching fresh book, valid token, 10 shares of depth and estimated
  taker fee. Recheck the gap at the actual observed ask.
- The bias input is a prior-day forecast median versus genuine routine METAR
  extrema from the exact station (same model, station, high/low and forecast
  horizon). Use the [Aviation Weather Center data API](https://aviationweather.gov/data/api/)
  on a completed local day, at least two hours after midnight. Require at
  least 22 hourly bins including the first and last hours and no observation
  gap exceeding two hours; reject sparse or conflicting temperatures. Retry
  until 24 hours after the day ends, then mark the day unusable. These are
  observation-based forecast verification, not inferred market payouts.
- Fit each model's median observed-minus-forecast residual to at most 28
  distinct station-days in the preceding 42 days, at least 14 valid prior
  dates required, clipping to ±2°C. Only observations verified before the new
  forecast snapshot may train its correction. Freeze the correction and sample
  count with that snapshot. Until a station/high-low combination meets the
  minimum, the corrected cohort does not trade. Raw-price continues.
- Official venue settlements (market condition and exact token) determine all
  paper payouts exactly as in the original ledger. Fees are included;
  unrealized positions do not contribute to ROI.
- Dashboard reports distinct compared and eligible event counts, entries,
  settlements, wins, losses, splits, realized and open cost, net and ROI by
  cohort and the contemporaneous raw-price subset; also shows warm-up status
  and forward paired model errors. Price cutoff was motivated by an exploratory
  prior subset, not statistically confirmed. Reassess only after more
  independent target days have settled; do not tune the declared v1 rules
  from the results or treat the warm-up and corrected samples as equivalent.

Limitations: official venue payout and the weather station's routine hourly
record are different purposes; incomplete routine coverage or corrections can
make forecasts incomparable, and real trading can incur additional slippage.
Github Actions delays mean entries may be skipped. No data is backfilled.
