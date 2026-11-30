# Project status

**As of:** 2026-11-30

## Completed
- Independent repository and public-data-only safety boundary.
- Formal strategy specification updated for complete per-exchange inventories, common intersection and slower convergence horizons.
- Read-only HTTPS adapters for Bitget USDT-FUTURES and MEXC broad contract catalog.
- Separate MEXC country-aware availability/configuration overlay; it does not silently restrict broad-universe membership.
- Full per-venue contract inventory and qualification exports, plus shared common-universe, unmatched and ambiguous files.
- Current complete common-universe audit and per-symbol ticker issue quarantine.
- Venue-native quantity units preserved; MEXC contract quantities normalized to base-asset units using contractSize.
- Paired ticker and depth capture defaults changed to the full shared universe (max_symbols=0).
- BBO paired observations decimated to one per underlying per minute; raw stream frames remain available.
- Depth paired screening observations decimated to one per underlying per minute; raw events and each depth snapshot remain persisted.
- Screening defaults relaxed to 120-second maximum book age and 60-second maximum source timestamp skew. Failed observations remain visible with quality flags.
- Separate stricter execution-time freshness requirements documented: 15-second book age per venue and 10-second pair timestamp skew. Actual fill engine still needs implementation.
- GitHub Actions workflows for tests, full-universe audit, BBO capture and depth capture.

## Latest verified inventory audit
- GitHub Actions tests: passed on commit 152aafdee44e8a10e90f55e1377e6cb374f8b021.
- Full inventory audit: passed on commit 452f0da934e6287188e044c5ad69c9e96211b462d.
- Bitget USDT-FUTURES contract inventory: **902**; qualifying USDT-linear perpetuals: **902**.
- MEXC broad contract inventory (/api/v1/contract/detail): **1,179**; qualifying USDT-linear perpetuals: **1,097**.
- MEXC country-aware overlay (/api/v1/contract/detail/country): **702**; 477 broad-catalog symbols were absent from this overlay. No cause is assumed; it remains a separate dataset.
- Common qualifying intersection: **511**.
- Qualified unmatched: Bitget **391**, MEXC **586**; ambiguous common identities **0**.
- Usable paired ticker rows: **511/511** common contracts.
- Nine other MEXC ticker rows lacked bid1; they were quarantined from ticker-spread observations, not removed from inventory.
- Median source timestamp skew: **1,732 ms**; median local response-receipt skew: **611 ms**. None of the 511 common pairs exceeded the provisional 60-second screening tolerance.

## Full-universe depth capture
- An earlier full-universe run used the country-aware-only MEXC catalog and is not accepted as the final broader 511-contract capture result.
- The current depth collector now queries the broad MEXC catalog and separately exports the country-aware overlay.
- Full-universe depth run using broad catalog: all 511 common contracts selected; Bitget acknowledged 511 subscriptions and emitted 439,333 snapshots. MEXC made 3,475 subscription requests across eight reconnects, but delivered no depth snapshots. The failure was traced to the collector not sending the MEXC-required ping while it was still subscribing (the warm-up took about 56 seconds). This run is classified as failed for paired coverage, despite the Bitget success.
- The collector now sends a heartbeat every 15 seconds during subscription warm-up and counts MEXC's symbol-less subscription acknowledgements separately from per-symbol snapshot coverage. A corrected 511-contract run is queued; its success is not yet verified.
- The previous five-contract smoke run (BTC, ETH, SOXL, XAU, EVAA) demonstrated public depth connectivity and unit normalization only. It is not full-universe coverage.
- No sequence-verified persistent incremental book reconstruction yet.

## Not yet completed
- Successful, audited full-universe paired depth capture using the broad common set, including per-symbol subscriptions/coverage and failure reasons.
- Long-duration repeated collection and capture-gap monitoring across the entire common universe.
- Persistent incremental order-book reconstruction, sequence/version continuity checks, snapshot recovery and reconnect-gap detection.
- Empirically calibrated liquidity, spread-data-quality and target-notional depth eligibility thresholds.
- Historical universe membership for expired/delisted instruments.
- Event-study and conditional convergence estimation across hours and days; adverse-divergence/time-to-convergence distributions.
- Full execution state machine and strict fresh-book gate before simulated entry/exit.
- Funding ledger, legging-risk model and simulated capital-transfer state machine.
- Historical backtest with independent chronological holdout, independent paper portfolio, restart recovery and equity/drawdown reports.

## Critical data limitation
The current depth collector stores repeated full-depth snapshots. It does not yet reconstruct a persistent incremental local book or enforce sequence/version continuity and recovery. No profitability or actual historical fill realism is established.

## Safety boundary
Public unauthenticated market-data endpoints only. No trading credentials, private endpoints, real orders, deposits, withdrawals or external bot control are implemented.