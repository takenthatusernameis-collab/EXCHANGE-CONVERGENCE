# Project status

**As of:** 2026-11-30

## Completed in foundation stage

- Repository initialized as an independent project.
- Strategy invariants and safety boundaries documented.
- Current public API capabilities reviewed for Bitget and MEXC.
- Complete common-universe matching model added using economic contract identity rather than symbol text.
- Separate current eligibility checks added for turnover, book freshness, cross-venue timestamp skew and near-mid depth.
- Signed log mid-spread signal added.
- Basic rolling Z-score and empirical percentile helpers added.
- Book-walk simulation added using normalized base quantities and quote-notional targets.
- Entry-side direction logic added: sell rich venue, buy cheap venue.
- Explicit fee and funding cash-flow calculations added.
- Unit tests and CI workflow added.

## Not yet completed

- Live REST/WebSocket exchange adapters.
- Contract metadata parsers and real response fixtures.
- Full pagination and complete-universe proof.
- Historical archive acquisition and data-quality audit.
- Paired Bitget/MEXC forward order-book collector.
- Event-study research and calibrated convergence probabilities.
- Full execution state machine and legging-risk model.
- Portfolio balances, transfer state machine and persistent ledger.
- Historical backtest, locked holdout and independent paper simulator.
- Equity/drawdown reports and scheduled data collection.

## Critical blocker / limitation

No paired historical MEXC order-book archive was verified in the reviewed public documentation. Backtests without that data must use clearly labeled execution scenarios. Forward book capture is required before execution realism can be independently evaluated.

## Current evidence status

- Strategy profitability: **untested**.
- Historical executable profitability: **not established**.
- Live paper performance: **not started**.
- Trading permissions: **none; project is public-data and simulation only**.
