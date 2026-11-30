# Project status

**As of:** 2026-11-30

## Completed
- Independent repository and public-data-only safety boundary.
- Strategy invariants and detailed execution specification.
- Read-only HTTPS adapters for Bitget USDT-M and MEXC USDT contracts.
- Current common-universe audit, with unmatched and ambiguous listings reported separately.
- Venue-native quantity units preserved; MEXC contract quantities normalized with contractSize.
- Paired ticker/BBO WebSocket collector with raw-frame persistence, local receive timestamps and public server-time clock calibration.
- Paired multi-level depth WebSocket collector:
  - Bitget Classic v2 books15 snapshot channel.
  - MEXC sub.depth.full with 20-level snapshots.
  - Raw WebSocket frames, parsed depth snapshots and paired observations persisted as JSONL artifacts.
  - Depth quantities normalized to base-asset units and visible depth expressed in USDT.
  - Timestamp freshness and cross-venue source-time skew quality gates.
- GitHub Actions workflows for tests, public-universe audit, BBO capture and depth capture.
- Unit tests for ticker/depth parsers, MEXC contract-size normalization, heartbeat parsing and timestamp handling.

## Current verification
- Latest completed CI test run before the final timestamp regression fixtures: passed.
- Depth collector smoke run: completed successfully over approximately 64.7 seconds.
- Smoke sample: 5 of 511 common contracts (BTC, ETH, SOXL, XAU, EVAA).
- Bitget snapshots: 2,401; MEXC snapshots: 554.
- Paired depth observations: 2,939; quality pass: 2,801 (95.3%).
- Median quote age: Bitget 89 ms; MEXC 94 ms.
- Median corrected source timestamp skew: 205 ms.
- Follow-up CI run for heartbeat and matching-engine timestamp regression tests: running.
- Strategy profitability: untested.
- Historical executable profitability: not established.
- Live paper performance: not started.

## Not yet completed
- Long-duration and repeated depth capture across progressively larger portions of the 511-contract common universe.
- Persistent incremental order-book reconstruction and sequence/version continuity checks.
- Snapshot recovery and explicit detection of packet loss, stale books, reconnect gaps and incomplete depth.
- Per-contract data coverage, update-rate, quote-age, spread-quality and depth distributions.
- Empirically calibrated liquidity, spread-data-quality and target-notional depth eligibility thresholds.
- Historical universe membership, including expired and delisted instruments.
- Convergence event studies, probability calibration and chronological independent holdout design.
- Full execution state machine, legging-risk model, funding ledger and simulated capital-transfer state machine.
- Historical backtest, independent paper portfolio, restart recovery and equity/drawdown reports.

## Critical data limitation
The latest successful depth capture is a short forward snapshot sample, not a long-term historical order-book dataset. Bitget books15 and MEXC sub.depth.full provide repeated full snapshots, but the collector does not yet maintain a sequence-verified persistent book across incremental updates or recover from missed updates. MEXC's public incremental depth channel is documented, but long-duration historical MEXC order-book archives comparable to Bitget's downloadable futures depth have not been verified. Any candle-only backtest must continue to label execution as modeled.

## Safety boundary
Public market-data endpoints only. No authenticated endpoints, trading credentials, order placement, deposits, withdrawals or external bot control are present.