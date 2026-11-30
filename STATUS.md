# Project status

**As of:** 2026-11-30

## Completed
- Public unauthenticated Bitget and MEXC market-data adapters; no private trading endpoints.
- Independent full contract inventories, per-venue qualification and canonical shared-universe intersection.
- Separate MEXC country-aware availability overlay.
- Full-universe BBO and multi-level depth capture workflows.
- One-minute paired screening observations with 120-second book-age and 60-second source-skew tolerances; failed observations remain flagged.
- MEXC contract-count to base-asset quantity normalization.
- Fail-closed cumulative round-trip profitability gate with explicit entry/exit fees, mid-relative VWAP shortfall, signed funding, transfer fees, capital opportunity cost, execution delay, capital lockup, cancel/replace costs, legging risk, emergency-exit reserve, model-uncertainty reserve and other costs.
- The gate requires an out-of-sample-validated probability-weighted forecast with model/holdout IDs, a SHA-256 validation-report digest, a strictly chronological training/holdout split, holdout sample count, validated-at timestamp, probability-calibration error below a predeclared ceiling, profitable and adverse scenarios, and scenario probabilities summing to one. The validation evidence is persisted in every authorized paper-entry event. It enforces 15-second local book-receipt age and 10-second clock-corrected source-timestamp skew. Expected net profit must strictly exceed the configured hurdle.
- Append-only paper entry ledger accepts only a validated `AuthorizedPairEntry`, persists the model/holdout, scenario, two-leg fill and complete friction audit, rejects duplicate IDs and a second open spread in the same ledger instance, and restores open entries after restart. It has no exchange connectivity.
- Unit tests cover authorized ledger persistence/restart and rejection of raw fills, alongside probability-weighted forecasts, adverse scenarios, unvalidated-model rejection, fill-side slippage, two-leg fee accounting, funding direction, delay/capital/cancel-replace costs, matched exit quantities and sides, hurdle equality, stale books and excessive timestamp skew.
- GitHub Actions workflows for tests, full-universe inventory audit, BBO capture and depth capture.

## Latest verified inventory audit
- Bitget USDT-FUTURES inventory: **902**, all 902 qualified as USDT-linear perpetuals.
- MEXC broad inventory: **1,179**; qualifying USDT-linear perpetuals: **1,097**.
- MEXC country-aware overlay: **702**; 477 broad-catalog symbols were absent from this overlay. No cause is assumed.
- Common qualifying intersection: **511**; unmatched qualifying Bitget: **391**; unmatched qualifying MEXC: **586**; ambiguous identities: **0**.
- Usable paired ticker rows: **511/511**. Median source skew: **1,732 ms**; median local receipt skew: **611 ms**.

## Verified full-universe capture runs
- **Depth run 46507098451**, commit `de2671d`: all **511/511** common contracts selected; all 511 observed on both venues; 468,854 Bitget and 76,404 MEXC full-depth snapshots; **2,044** paired observations (four per contract), **2,043 passing (99.95%)**. The sole failed observation was correctly flagged for 74.0-second source skew on CLANKER, above the 60-second screen tolerance; it was not silently discarded. Median book ages: Bitget 1,924 ms, MEXC 2,041 ms; median source skew 1,301 ms. MEXC emitted 511 connection-level subscription acknowledgements, zero subscription-error frames and two transient connection errors; all 511 symbols still produced depth snapshots on both venues.
- **BBO run 46508167424**, commit `b3eb238`: all **511/511** common contracts selected and paired; **2,555** paired observations (five per contract), all 2,555 passing screening quality. Median quote ages: Bitget 100 ms, MEXC 1,872 ms; median clock-corrected source skew 2,870 ms; median receive skew 433 ms. Two crossed BTC ticker frames from MEXC were rejected by the parser; BTC still had valid observations and remained in the 511-symbol paired set.
- An earlier depth attempt failed because the MEXC heartbeat was not sent during the 56-second subscription warm-up. The collector was corrected to ping every 15 seconds; the successful full-universe run above verifies the correction.
- These short capture windows prove connectivity and screening coverage, not persistent local-book reconstruction, realistic historical fills or profitability.

## Not yet completed
- Paper exit/close events, realized PnL/funding reconciliation and capital-transfer state transitions; the current ledger safely books authorized entries but does not yet close or recycle positions.
- Long-duration repeated collection and capture-gap monitoring across the common universe.
- Persistent incremental order-book reconstruction with sequence/version continuity, snapshot recovery and reconnect-gap detection.
- Empirically calibrated liquidity, turnover, target-notional depth and fee assumptions.
- Historical universe membership for expired/delisted instruments.
- The actual convergence forecast/event-study model and evidence required to generate validated forecasts across 1h, 4h, 12h, 24h, 3d and 7d.
- Funding ledger, sequential-leg execution simulation, legging-risk model and simulated capital-transfer state machine.
- Historical backtest with an independent chronological holdout, close/reopen-aware paper accounting and equity/drawdown reports.

## Critical limitation
The profitability gate is now enforced at the paper-entry ledger boundary: raw modeled fills cannot be booked. The ledger currently supports authorized entry persistence only, not a complete close/reopen portfolio lifecycle. No validated forecast model currently exists, so no opportunity can yet be authorized through a production research workflow. No profitability claim is established. The live depth collector still stores repeated full-depth snapshots; the new incremental state engine is isolated and unit-tested but has not yet been wired into the live sockets, persistence layer or 511-contract workflow.

## Safety boundary
Public unauthenticated market-data endpoints only. No trading credentials, private endpoints, real orders, deposits, withdrawals or external bot control are implemented.
\n## Incremental-book implementation checkpoint — 2026-11-30\n- Added `src/exchange_convergence/orderbook.py` as a pure state machine, deliberately separated from network I/O. It preserves original decimal strings for Bitget checksum calculation, applies absolute quantity updates, deletes zero-quantity levels, sorts and bounds the retained book, rejects duplicate/malformed levels and crossed/empty books, and clears all state on any integrity failure.\n- Bitget mode requires a checksum by default and invalidates on checksum mismatch. MEXC mode requires a snapshot version and accepts only `previous_version + 1`; missing, repeated, skipped or out-of-order versions invalidate the book. A new complete snapshot replaces old state and is the only recovery path currently implemented in the state machine.\n- MEXC quantities are normalized to base units only at publication using `contract_size_base`; native raw quantities remain available for deterministic state updates.\n- Added `tests/test_orderbook.py` for snapshot initialization, raw-text checksum handling, checksum mismatch, absolute replacement, zero deletion, missing checksum, MEXC version gaps, contract-size normalization, crossed/malformed/duplicate levels and snapshot recovery.\n- GitHub Actions test run [46521231222](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46521231222) passed on commit `1e44c71`.\n- **Not claimed:** no live incremental subscriptions, MEXC snapshot/delta race buffer, Bitget channel compatibility proof, durable book journal/checkpoint, reconnect recovery in the network layer, 511-contract incremental capture or ticker cross-validation yet.\n

## Incremental-book implementation checkpoint — 2026-11-30
- Added `src/exchange_convergence/orderbook.py` as a pure state machine, deliberately separated from network I/O. It applies absolute quantity updates, deletes zero-quantity levels, sorts and bounds the retained book, rejects duplicate/malformed levels and crossed/empty books, and clears all state on any integrity failure.
- Bitget mode uses the current UTA v3 `seq`/`pseq` protocol: the first incremental update must bridge the snapshot sequence within the documented `[pseq, seq]` interval; every subsequent update must have `pseq == previous seq` and an increasing `seq`. The current UTA protocol removed the checksum field in May 2026; the state engine does not incorrectly require the obsolete CRC32 field.
- MEXC mode requires a versioned snapshot and accepts only `previous_version + 1`; missing, repeated, skipped or out-of-order versions invalidate the book. A new complete snapshot replaces old state and is the only recovery path currently implemented in the state machine.
- MEXC quantities are normalized to base units only at publication using `contract_size_base`; native raw quantities remain available for deterministic state updates.
- Added `tests/test_orderbook.py` for Bitget snapshot bridging and sequence gaps, MEXC version gaps, absolute replacement, zero deletion, contract-size normalization, crossed/malformed/duplicate levels and snapshot recovery.
- **Not claimed:** no live incremental subscriptions, MEXC snapshot/delta race buffer, durable book journal/checkpoint, reconnect recovery in the network layer, 511-contract incremental capture or ticker cross-validation yet.
