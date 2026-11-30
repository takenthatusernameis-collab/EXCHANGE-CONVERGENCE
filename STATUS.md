# Project status

**As of:** 2026-11-30

## Completed

- Repository initialized as an independent project with public-data-only boundaries.
- Strategy invariants and detailed execution specification documented.
- Read-only HTTPS client with timeouts, retry handling and conservative per-venue pacing.
- Bitget USDT-M contract, all-ticker and merged-depth adapters.
- MEXC contract-detail, all-ticker and depth adapters.
- Venue-native quantity units preserved in contract metadata.
- MEXC depth contract counts normalized to base-asset quantity using each contract's contractSize.
- Current common-universe matching by canonical economic identity, not symbol text.
- Full common-universe / unmatched / ambiguous outputs separated from diagnostic depth sample.
- Paired all-ticker snapshot with signed log-mid spread, executable top-of-book gross edge and cross-venue timestamp skew.
- Paired diagnostic REST depth snapshots ranked by weaker-venue turnover, without excluding unsampled contracts.
- Adapter fixtures test both venues' metadata/ticker/depth schemas and quantity normalization.
- GitHub Actions test workflow and public-universe audit workflow added.

## Current verification

- Core and adapter unit tests: passed in GitHub Actions.
- Live exchange audit: first public endpoint run is in progress / result to be recorded after artifact inspection.
- Strategy profitability: untested.
- Historical executable profitability: not established.
- Continuous paired-book capture: not implemented.
- Live paper performance: not started.

## Not yet completed

- Inspect the first actual exchange audit artifact and resolve any API/schema issues it identifies.
- Complete metadata quarantine reporting for malformed contract rows.
- Continuous paired WebSocket order-book collector with sequence/version integrity and snapshot recovery.
- Persistent long-duration raw paired-book storage and capture-coverage monitoring.
- Data-derived liquidity, spread-quality and target-size depth thresholds.
- Historical universe membership, including expired/delisted instruments.
- Convergence event studies, probability calibration and chronological holdout design.
- Full execution state machine, legging-risk model, funding ledger and simulated capital-transfer state machine.
- Historical backtest, independent paper portfolio, restart recovery and equity/drawdown reports.

## Critical data limitation

The current CLI performs a one-time REST depth sample. It is not a continuous order-book archive. MEXC documents a bounded latest-N depth snapshot endpoint and public incremental depth WebSocket, but no verified long-duration historical order-book dataset comparable to Bitget's downloadable futures depth. Any candle-only backtest must continue to label execution as modeled.

## Safety boundary

Public market-data endpoints only. No authenticated endpoints, trading credentials, order placement, deposits, withdrawals or external bot control are present.
