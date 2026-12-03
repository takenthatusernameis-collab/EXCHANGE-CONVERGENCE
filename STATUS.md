## Freshness-aware final execution refresh — 2026-12-03

- Paper simulation [#232](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/47041187160) passed the full workflow but had 401 Bitget receipt-age failures and 101 stale candidate features. Its candidate refresh took approximately 133 seconds for 503 assets; the earliest observations aged beyond the strict 15-second execution-book and 120-second candidate-feature limits before authorization.
- The production workflow now validates the full-universe walk-forward model before a bounded final execution refresh. It refreshes the eight highest-ranked candidates by expected gross P&L, conservative convergence probability and absolute latest spread, plus any open position. This is prioritization only; it is not a Z-score, spread, gross-profit or net-profit entry cutoff. Full exchange-universe capture and research remain unchanged.
- After the short refresh, the live feature is recomputed from the refreshed paired spread against the same prior-only historical daily basis distribution. The validated training/holdout and its probability/scenario calibration are preserved; the model is not retrained on the fresh candidate quote. The forecast integrity hash is regenerated and checked.
- Candidate refresh bursts are excluded from the one-minute execution-risk tape. Production entry authorization now requires both a successful paired-book/funding refresh and a matching refreshed forecast feature; missing or failed refresh metadata suppresses new entries.
- The 15-second paired-book limit, 10-second source/receive skew limits, 120-second feature freshness, one-hour validated-report maximum age, independent holdout, fee/funding checks, sequential execution safeguards, positive expected-net-profit hurdle and paper-only boundary remain unchanged. No real exchange order capability is added.

# Project status

## Profitability-only candidate threshold — 2026-12-03

- Removed the hard `|z| >= 1.5` and fixed absolute-spread cutoff from historical event selection. Z-score remains a descriptive/calibration feature only; forecasts now have an explicit `below_1.5` stratum with its own training, holdout, asset, block and calibration coverage requirements.
- The 24-hour candidate forecast is emitted for all non-zero screened current spreads with sufficient historical lookback. No forecast is allowed unless the chronological independent holdout and full scenario-partition rules validate.
- Final entry authorization remains candidate-specific: probability-weighted expected gross P&L must strictly exceed cumulative entry/exit fees, entry/exit VWAP shortfall and any available measured execution-delay estimate, adjusted by signed currently applicable next-settlement funding, plus the 0.01 USDT minimum expected-net-profit hurdle.
- The exact required gross-P&L hurdle is now published as `required_expected_gross_pnl_usdt` in candidate diagnostics. All other fresh-book, funding, balance, quantity, paired-execution and paper-safety checks remain in force.

## Current stop-loss and delay-estimate policy — 2026-12-03

- The only stop-loss is a paired close when either leg's net P&L reaches **−90% of that leg's actual entry margin**. Both legs are closed together; the threshold is calculated independently using each executed entry notional divided by configured leverage.
- The leg-level net calculation includes the leg's allocated entry and exit fees, execution-delay estimate when available, additional costs and signed realized funding. The exchanges' collateral is not netted across venues.
- Removed: the −20% combined-margin pair stop, the −50% per-leg stop, the 25% adverse-spread expansion stop and the forced 24-hour close. The 50% basis-convergence take-profit and economic remaining-value switching remain.
- The empirical P95 execution-delay estimate is non-blocking. It is computed from available synchronized observations even below the prior 30-observation threshold. With no valid synchronized observations it is explicitly recorded as unavailable, omitted from expected cost, and does not block paper-entry authorization.
- Entry still requires the separate validated forecast, fresh books, complete fee/funding metadata, balanced executable sizing, sequential-entry safety, margin and positive-net-profit checks. Paper-only operation is unchanged.

## Superseded cumulative pair stop-loss policy — 2026-12-03

- Primary exit protection now evaluates the hedged position as one unit. It triggers when cumulative net pair P&L is at or below **−20% of combined deployed margin**, with combined margin calculated from each executed leg's notional divided by configured leverage.
- The net calculation includes both legs' executable close marks, entry and exit fees, the persisted one-time modeled entry-delay estimate, additional allocated costs, and realized signed funding. Entry/exit slippage is embedded in executed fill VWAPs and is not subtracted a second time.
- The entry-delay estimate is persisted with the open paper position, included in the stop calculation and deducted once at final paper close. It is allocated between venue P&Ls pro rata to executed entry notionals so the venue ledger still reconciles to the pair result.
- A separate **50% of individual leg margin** emergency guard remains for venue-specific collateral risk. The exchanges do not share margin; this is a paper fail-safe and not a prediction of either venue's liquidation price or maintenance-margin calculation.
- Venue-level net P&L must reconcile to pair net P&L within a strict **1e-18 USDT** Decimal-rounding tolerance. The residual is exposed separately in cycle diagnostics and does not alter either leg's independently calculated P&L; larger discrepancies fail closed.
- Exit diagnostics now publish pair gross/net P&L, cumulative net costs, combined margin, primary stop threshold and each venue's net P&L/emergency threshold. The paper simulation remains paper-only.

## Superseded earlier per-leg margin policy — 2026-12-03

- Each leg's emergency loss guard is **20% of that leg's actual entry margin**, calculated as its executed entry notional divided by configured leverage.
- Rich and cheap legs receive separately calculated USDT thresholds, so the limits follow actual leg sizing and remain correct when paper capital or the executed notional changes. The previous 10 USDT figure was only the result at the 100 USDT capital baseline and current sizing.
- At the present 2× leverage and 100 USDT notional per leg, the threshold remains 10 USDT per leg. At 400 USDT notional per leg it becomes 40 USDT; at 20 USDT notional it becomes 2 USDT.
- This is a paper-exit risk rule only. It does not change initial capital, leverage, entry authorization, or exchange connectivity.

## Signed funding and measured execution delay restored — 2026-12-03

- Entry profitability now includes entry/exit taker fees, entry/exit book-walk slippage, a measured execution-delay estimate and a signed funding cash-flow estimate. The entry signal has no minimum Z-score or absolute-spread cutoff; Z-score is forecast stratification only, including the separately validated below-1.5 stratum. A candidate must clear cumulative net frictions plus the 0.01 USDT expected-net-profit hurdle.
- Funding uses each venue's currently published rate and settlement/update timestamps. The rich leg is short (positive rates pay it; negative rates charge it); the cheap leg is long (the reverse). The forecast includes only a next settlement when current-rate timing metadata says that rate applies. Later unpriced settlements are reported as unpriced and are not assumed to be negative or positive.
- Execution delay is optionally estimated from the 95th percentile of available absolute spread change plus both venue absolute returns over adjacent 30–90 second observations. The former 30-observation minimum gate is removed; when no synchronized observations exist, the estimate is marked unavailable and omitted without blocking entry. The estimate remains separate from fees and current-book slippage.
- Expected net P&L is forecast gross P&L minus fees, slippage and delay, plus signed funding receipts (or minus funding payments). Funding can either reduce or increase net friction depending on both funding rates and the long/short directions.
- P99 legging-risk, stress-scenario emergency-unwind, capital-lockup and model-uncertainty reserves remain excluded from expected expenses. Sequential-entry and emergency-unwind replays remain hard pass/fail execution safeguards. Actual settled funding remains reconciled into realized paper P&L at exit.
- Independent forecast validation, fresh paired books, fee metadata, contract precision, balanced sizing, margin, clock and the **0.01 USDT** minimum-net-profit hurdle remain in place. No trading permissions or exchange connectivity were added.

## Validated forecast and profitability gate restored — 2026-12-03

- The exploratory spread-only entry bypass has been removed. The foreground paper runner again selects candidates from the current validated forecast report; a quality-passed spread observation by itself cannot authorize an entry.
- Each candidate must pass the chronological independent forecast-validation checks and the complete paired execution authorization. Probability-weighted expected gross P&L must cover cumulative modeled net frictions and exceed the minimum expected-net-profit hurdle of **0.01 USDT**.
- The profitability budget contains entry/exit taker fees, entry/exit book-walk slippage, measured execution delay and signed next-settlement funding when current-rate timestamps support it. Unpriced future settlements and probabilistic/capital reserves are not extrapolated. Actual settled funding is reconciled at exit. Missing or stale fee, funding schedule, contract, depth or clock evidence fails closed.
- The paper ledger again requires a complete profitability authorization object. No forecast or expected-return value is fabricated. A rejected candidate remains NO_TRADE.
- This remains strictly paper-only: no private exchange endpoints, authenticated orders, testnet orders, transfers or withdrawals.

## Run #225 release-permission fallback and #226 status — 2026-12-03

- Run [#225](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46997103240) completed the full market-data, research, portfolio-decision, paper-ledger persistence, equity-curve publication and 30-day artifact-upload pipeline. The final daily GitHub Release creation alone failed with HTTP 403 `Resource not accessible by integration`; no earlier workflow step failed.
- Run #225's decision was `NO_TRADE`: no position opened, no trade P&L was booked, and the 100 USDT paper equity remained unchanged. EVAA and XAU could not produce a balanced executable pair at the available exchange precision/capacity. The authorization gates were not relaxed.
- The durable paper-state branch and main equity-curve files were published successfully. The complete run artifact was uploaded successfully (artifact ID 15669725776, 30-day retention).
- The daily GitHub Release is now a best-effort mirror: if GitHub denies release creation or asset upload, the workflow emits a warning and relies on the already-uploaded run artifact plus durable state branches, rather than marking an otherwise-complete paper cycle as failed. This does not claim that Release publishing permissions were repaired.
- Run [#226](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46997125861) was created immediately after #225 and began its main job at 2026-12-03 00:07:43 UTC. At the latest inspection, setup and state restoration had succeeded and full-universe Bitget–MEXC capture was in progress. It uses the pre-fallback workflow revision, so the new Release fallback applies to subsequent runs, not to #226 itself.

## Run #224 audit and paired-capacity correction — 2026-12-03


- Run [#224](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46990612130) completed its portfolio decision and persisted its report and equity curve. The result was `NO_TRADE`, 100.00 USDT paper equity, zero open positions and zero realized P&L.
- Candidate-specific blockers: EVAA had a 1.45365 USDT rounded-notional gap; PEPE's legs were balanced to a 0.0008071 USDT gap but were rejected by the old 90%-of-balance-cap utilization floor; XAU had a 3.63657 USDT gap; TRX had expected net P&L of -0.90824 USDT after 0.98774 USDT of modeled frictions versus 0.07950 USDT expected gross P&L.
- The follow-up Python sizing correction searches down to exchange-derived minimums, reprices each exchange-rounded quantity against captured depth, and no longer imposes an artificial 90% utilization floor. Exchange minimums, maximum 1% pair-imbalance and positive expected net profitability remain mandatory.
- A coarse-quantity-grid regression test covers correctly balanced pairs using less than 90% of the theoretical cap. The sizing change passed CI [#680](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46994250256), including Effect-specific-independent Python lint/tests and the full repository suite. The current main revision should be revalidated by CI after this rollback.
- The candidate risk-evidence tape remains sourced from the existing Python paper-capture workflow; there is no separate TypeScript sampler or additional scheduled workflow. The 30-valid-adjacent-observation authorization requirement remains unchanged.
- The revised sizing logic has not yet been assessed in a completed paper cycle; the next run must determine whether PEPE, EVAA or XAU now pass precision balancing and all remaining authorization gates.

**As of:** 2026-12-03. The foreground paper-simulation workflow is scheduled every 15 minutes, with manual dispatch and serialized paper-state persistence. Current-main CI passed after the capture recovery and MEXC rate-limit fixes. Automated tests cover a complete PaperLedger-backed ENTER → EXIT → restart reconstruction cycle; end-to-end live paper entry remains to be verified.

## Live activation and entry-gate correction — 2026-12-03

- The paper strategy evaluator and paper-entry authorization path are enabled on every completed cycle. `strategy_entries_enabled` means the evaluator is running; `paper_entry_authorized` reports whether a candidate passed this cycle's complete gates.
- Multi-day capture, persistence and incremental-protocol canary metrics remain operational-reliability evidence; they do not waive candidate-specific authorization. Entries again require a current independently validated forecast and expected net P&L after fees, slippage, measured execution delay and signed funding to exceed the 0.01 USDT hurdle.
- Candidate-specific authorization requires fresh synchronized executable books, clock calibration, complete historical/current funding evidence, contract precision and minimums, balanced sequential fills, legging/emergency-unwind stress, measured costs and venue margin. Independent forecast validation and positive expected net value after all modeled frictions are mandatory entry gates.
- The owner-only GitHub recovery command is `/activate-live-paper-simulation` as a new comment on an open repository issue. Its bridge cancels only foreground runs older than two hours, preserves recent queued/running runs, and dispatches a fresh cycle only when the foreground runner is idle. No exchange orders or private endpoints are introduced.

## Current operating state — paper evaluator enabled, entries fail closed individually

**Paper capital configuration:** 100 USDT total, split 50 USDT per venue; 2× leverage per leg; target up to 100 USDT notional per leg (200 USDT combined gross notional), constrained by contract minimums, precision, depth and available paper balances. This is paper accounting only. The prior 10 USDT ledger has no recorded trades; the 90 USDT increase is already recorded as a virtual capital contribution, separately from trading P&L.

- The recurring workflow is a single integrated cycle on a 15-minute trigger cadence: full-universe capture → matched historical basis and funding → matured event outcomes → chronological forecast → candidate-scoped fresh books → full-friction execution authorization → ENTER / HOLD / EXIT / SWITCH / NO_TRADE → persistent ledger and evidence archive. A trigger cadence is not a guarantee that every long-running cycle finishes within 15 minutes.
- Forecast validation is now real and independent rather than descriptive: the persisted report records **3,327 training events / 1,881 holdout events**, **51 training / 22 independent holdout blocks**, and four current candidate forecasts. The report is marked `validated_walk_forward_forecast`.
- The 180-day daily-basis store contains **86,124 matched completed daily observations** across the 511-symbol common universe. These closes are a historical basis proxy, not historical executable order books.
- Prior research backfills achieved complete common-universe funding coverage; the latest persisted paper cycle still reports missing Bitget history for BTCUSDT and EVAAUSDT, so those candidates remain fail-closed until fresh complete records are captured.
- The latest persisted paper-state snapshot (cycle #222, 2026-12-02 22:20:39 UTC) is **100.00 USDT equity**, with 34 valid equity marks, no open positions and no realized P&L. It contains the historical 10 USDT baseline plus a separately recorded 90 USDT virtual contribution. This is simulated capital, not exchange funds or trading profit.
- The latest persisted cycle #222 captured complete funding and validated the independent holdout forecast, then returned NO_TRADE: only 12 synchronized one-minute spread/leg returns were available versus 30 needed for legging-risk calibration; one candidate still had a 21.81 USDT notional imbalance after precision rounding; and a candidate's forecast gross profit (0.146 USDT) was below modeled frictions (0.940 USDT), for expected net P&L of -0.794 USDT. These are candidate-specific reasons not to open a paper position; do not lower risk or profitability gates to force one.
- The unified workflow now captures five minutes of synchronized full-universe depth per cycle to build the risk sample without weakening its 30-observation requirement. The portfolio cycle also records a ledger rejection as NO_TRADE instead of aborting the whole workflow.
- Latest operational-reliability snapshot: 2/3 distinct capture days, 2/3 distinct canary days, and 14/16 successful protocol canaries (87.5%) at cycle #222. Continue collecting genuine evidence and display these warnings; they are not a paper-entry kill switch.

## Completed capabilities

- Public unauthenticated Bitget and MEXC adapters and a 511-contract common USDT-linear perpetual universe.
- Full-universe paired market and depth capture, data-quality screening, MEXC/Bitget timestamp calibration, and candidate-scoped fresh public REST book refresh.
- 180-day matched daily basis history with durable state and explicit source-quality checks.
- Historical/current funding capture for signed next-settlement estimates when current-rate timestamps apply, plus realized settlement reconciliation; unknown later rates are not extrapolated.
- Chronological, non-overlapping 24-hour convergence model with independent holdout blocks, calibrated scenario probabilities, Brier baseline comparison and report-hash verification.
- Candidate execution authorization using exchange contract metadata, fee/slippage and measured delay costs, signed published-rate funding estimates, depth walking, precision/minimum-order constraints, sequential/partial-fill and emergency-unwind safety checks, plus independent forecast and positive expected net profit.
- Append-only paper ledger with separate venue cash, reserved margin, matched entry/exit fills, per-venue realized P&L, funding/cost reconciliation and restart reconstruction.
- Unified portfolio state machine with ENTER, HOLD, EXIT, SWITCH and NO_TRADE decisions; switching requires a horizon-matched remaining-value forecast and complete switching-cost hurdle. Multi-day capture/persistence/canary reliability is reported as operational telemetry; candidate-specific authorization remains the entry gate. Existing positions remain eligible for safe exit management.
- Durable `paper-state` and `research-state` branches, audit reports, compact artifacts and daily full-evidence Release publishing.
- No real orders, private exchange endpoints, testnet orders, transfers or withdrawals.

## Current limitations

1. **The live workflow has not yet recorded an end-to-end position lifecycle.** The automated tests now execute a real paper-cycle entry, full paired exit and restart reconstruction through `PaperLedger`, but the latest persisted portfolio still has no position. A real paper entry and subsequent live-cycle management remain the final deployment verification.
2. **Candidate execution feasibility is contract-specific.** Current candidates have failed minimum order size, quantity-step matching or legging-risk sample gates. More observations and feasible candidate contracts are required; do not lower precision, imbalance or risk gates to force a fill.
3. **Multi-day operational reliability is still accumulating.** The rolling capture and incremental-depth canary thresholds require genuine repeated cycles across multiple UTC days. These metrics qualify infrastructure reliability but do not globally suppress exploratory paper-entry evaluation in current main.
4. **Historical basis is a daily-close proxy.** It does not reconstruct historical bid/ask spreads, depth, fees, funding or fills. Execution and risk costs are therefore evaluated against current refreshed books and observed execution-risk data.
5. **Venue capital is pre-funded in the paper model.** No real transfer or rebalancing occurs. Cross-venue transfer delays/costs are not part of this strategy policy because each venue is funded independently; this assumption must remain explicit.
6. **No profitability claim is established.** Every candidate must still clear independent forecast validation and positive expected-net-profit after cumulative estimated frictions; successful paper authorization is not proof of future profitability.

## Latest verified inventory audit
- Bitget USDT-FUTURES inventory: **902**, all 902 qualified as USDT-linear perpetuals.
- MEXC broad inventory: **1,179**; qualifying USDT-linear perpetuals: **1,097**.
- MEXC country-aware overlay: **702**; 477 broad-catalog symbols were absent from this overlay. No cause is assumed.
- Common qualifying intersection: **511**; unmatched qualifying Bitget: **391**; unmatched qualifying MEXC: **586**; ambiguous identities: **0**.
- Usable paired ticker rows: **511/511**. Median source skew: **1,732 ms**; median local receipt skew: **611 ms**.

## First accepted full-universe incremental capture — run 46551284607 (2026-12-01)

- GitHub Actions run: [46551284607](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46551284607), commit `e739e5a`. The 600-second observation plus 120-second recovery-grace job completed successfully.
- Common universe: **511/511** selected. Bitget: **511/511** valid books at completion, 507 fresh, 2,690,540 incremental updates, 13/13 shards retired cleanly, zero reconnects and zero integrity failures. MEXC: **511/511** valid books, 511 fresh, 9,177,812 incremental updates, 13/13 shards retired cleanly, zero reconnects, zero snapshot failures and zero terminal shard errors.
- Paired screening: **5,110** scheduled observations; **4,758** passed screening quality and **352** retained explicit failures. Every one of the **511** contracts passed at least once. The final acceptance sample retained 511/511 rows: 505 passed final-row quality and six failed source-skew and/or Bitget book-age checks; all six had passed at least once earlier in the run.
- Operational gate: **passed**. Both venues had complete snapshot coverage and valid books for all 511 contracts at completion; every symbol had at least one quality-passing pair; there were no terminal shard errors.
- Compact Actions evidence artifact: **44,846 bytes**. Its manifest verifies 511 rows, 511 final acceptance samples, zero fallback rows and zero missing rows. This run preceded the daily Release-archive workflow merge, so its retained Actions artifact is compact final-sample evidence rather than the full minute-by-minute series.

## Second accepted full-universe incremental capture — run 46552901378 (2026-12-01)

- GitHub Actions run: [46552901378](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46552901378), commit `27f682470d5ad055a9d07136ad70e72784ebd5da`. The 600-second observation plus 120-second recovery-grace job completed successfully.
- Common universe: **511/511** selected. Bitget: **511/511** valid books at completion, 509 fresh, 2,706,872 incremental updates, 13/13 shards retired cleanly, zero reconnects and zero integrity failures. MEXC: **511/511** valid books and fresh, 9,687,499 incremental updates, 13/13 shards retired cleanly, zero reconnects, zero snapshot failures and zero terminal shard errors.
- Paired screening: **5,110** observations; **4,751** passed quality and **359** retained explicit failures. Every one of the **511** contracts passed at least once. The final acceptance sample retained 511/511 rows: 508 passed final-row quality and three failed source-skew and/or Bitget book-age checks; all three had passed at least once earlier in the run.
- Operational gate: **passed**. Both venues had complete snapshot coverage and valid books for all 511 contracts at completion; every symbol had at least one quality-passing pair; there were no terminal shard errors.
- Compact Actions evidence: 44,938 bytes. Its manifest verifies 511 rows, 511 final acceptance samples, zero fallback rows, zero missing rows and `operational_pass=true`. The full daily Release ZIP was uploaded successfully: [download full evidence ZIP](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/releases/download/capture-2026-12-01/exchange-convergence-full-evidence-46552901378-attempt-1.zip) (6,972,151 bytes). The Release workflow step completed successfully; raw WebSocket frames were not recorded.

## Verified full-universe capture runs
- **Depth run 46507098451**, commit `de2671d`: all **511/511** common contracts selected; all 511 observed on both venues; 468,854 Bitget and 76,404 MEXC full-depth snapshots; **2,044** paired observations (four per contract), **2,043 passing (99.95%)**. The sole failed observation was correctly flagged for 74.0-second source skew on CLANKER, above the 60-second screen tolerance; it was not silently discarded. Median book ages: Bitget 1,924 ms, MEXC 2,041 ms; median source skew 1,301 ms. MEXC emitted 511 connection-level subscription acknowledgements, zero subscription-error frames and two transient connection errors; all 511 symbols still produced depth snapshots on both venues.
- **BBO run 46508167424**, commit `b3eb238`: all **511/511** common contracts selected and paired; **2,555** paired observations (five per contract), all 2,555 passing screening quality. Median quote ages: Bitget 100 ms, MEXC 1,872 ms; median clock-corrected source skew 2,870 ms; median receive skew 433 ms. Two crossed BTC ticker frames from MEXC were rejected by the parser; BTC still had valid observations and remained in the 511-symbol paired set.
- An earlier depth attempt failed because the MEXC heartbeat was not sent during the 56-second subscription warm-up. The collector was corrected to ping every 15 seconds; the successful full-universe run above verifies the correction.
- These short capture windows prove connectivity and screening coverage, not persistent local-book reconstruction, realistic historical fills or profitability.
- **Incremental-depth canary run 46522772436**, commit `504c17a`: 60-second BTC canary on both venues. Bitget UTA v3 initialized and applied **1,149** incremental updates; MEXC initialized from REST version `44038595219` and applied **39,808** incremental updates, including **one successful depth_commits bridge** applying one missing version. At the end, reconstructed BBO matched the independent REST ticker snapshot on both venues: **0 bps bid difference and 0 bps ask difference** on Bitget and MEXC. This is a single-symbol protocol canary only, not a 511-contract validation.

## Not yet completed
- A successful end-to-end GitHub Actions paper entry followed by subsequent HOLD, EXIT and restart-recovery cycles. Unit tests cover the lifecycle; the persisted live paper ledger currently has no open or closed positions.
- Candidate-specific empirical execution feasibility for the current shortlist: the latest cycle rejected candidates for insufficient one-minute leg-risk samples, minimum order size and quantity-step imbalance.
- Multi-day reliability, capture-gap monitoring and incremental-depth canary evidence. These continue collecting and remain required to claim sustained infrastructure reliability, but are not a global paper-entry gate.
- Additional live fault-injection and naturally occurring incident evidence for MEXC symbol-local and whole-shard recovery. The recovery paths are implemented and covered by tests; run `46543970876` recovered 10 symbol-level incidents, while run `46551284607` required no resnapshots or reconnects.
- Historical universe membership for expired/delisted instruments and longer-horizon forecast evaluation beyond the current 24-hour model.
- No profitability claim or live-trading readiness is established. The system remains strictly paper-only.

## Critical limitation
The 24-hour convergence forecast and full-universe funding evidence now exist, and the unified paper state machine is connected to candidate-scoped execution authorization and the append-only ledger. This is not yet a verified operating strategy: no candidate has passed all current minimum-size, quantity-precision, legging-risk, funding and net-profit gates, and no paper position has been opened. Multi-day reliability remains a separately reported infrastructure-quality measure. Preserve NO_TRADE until a candidate genuinely clears every gate. The ledger and lifecycle are paper-only; the workflow has no real-order capability.

## Safety boundary
Public unauthenticated market-data endpoints only. No trading credentials, private endpoints, real orders, deposits, withdrawals or external bot control are implemented.

## Incremental-book implementation checkpoint — 2026-11-30
- Added `src/exchange_convergence/orderbook.py` as a pure state machine, deliberately separated from network I/O. It applies absolute quantity updates, deletes zero-quantity levels, sorts and bounds the retained book, rejects duplicate/malformed levels and crossed/empty books, and clears all state on any integrity failure.
- Bitget mode uses the current UTA v3 `seq`/`pseq` protocol: the first incremental update must bridge the snapshot sequence within the documented `[pseq, seq]` interval; every subsequent update must have `pseq == previous seq` and an increasing `seq`. The current UTA protocol removed the checksum field in May 2026; the state engine does not incorrectly require the obsolete CRC32 field.
- MEXC mode requires a versioned snapshot and accepts only `previous_version + 1`; missing, repeated, skipped or out-of-order versions invalidate the book. A new complete snapshot replaces old state and is the only recovery path currently implemented in the state machine.
- MEXC quantities are normalized to base units only at publication using `contract_size_base`; native raw quantities remain available for deterministic state updates.
- Added `tests/test_orderbook.py` for Bitget snapshot bridging and sequence gaps, MEXC version gaps, absolute replacement, zero deletion, contract-size normalization, crossed/malformed/duplicate levels and snapshot recovery.
- Added `depth_protocols.py` and `tests/test_depth_protocols.py` for strict Bitget UTA v3 `topic=books` snapshot/update parsing, Classic-vs-UTA schema rejection, MEXC `push.depth`, REST snapshot and `depth_commits` parsing, acknowledgement/heartbeat/error handling and native quantity field preservation.
- Added `incremental_depth_canary.py` and `.github/workflows/incremental-depth-canary.yml`: a public-only, one-symbol diagnostic that buffers MEXC updates while taking a REST snapshot, validates contiguous versions, recovers a complete gap from public depth commits, and compares final local BBO to independent public REST tickers. The 60-second BTC canary passed on run `46522772436`.
- Latest test run [46535119977](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46535119977) passed: **115 tests**.
- **Not claimed:** no production integration of incremental feeds into the existing 511-contract collectors, no automatic reconnect controller, no durable book journal/checkpoint or restart recovery, no multi-symbol/full-universe incremental validation, and no profitability evidence.


## Sharded incremental capture deployment — 2026-12-01

- Added src/exchange_convergence/incremental_capture.py and the exchange-convergence-incremental-capture CLI.
- The complete common universe is rebuilt from the two public exchange inventories at the start of every run. --max-symbols 0 is the production default; a positive value is explicitly diagnostic only.
- Each venue is sharded in batches of 40 symbols. This is intentionally conservative: Bitget's official UTA Quick Start recommends fewer than 50 channel subscriptions per connection. The MEXC batch size is an implementation safety setting, not a claim about a published MEXC futures hard limit.
- Bitget books use UTA v3 snapshot plus seq/pseq updates. MEXC books use incremental sub.depth, buffered updates during serialized REST snapshot acquisition, strict version continuity, and public depth_commits recovery when a complete bridge is available.
- On shard disconnect or integrity failure, every book in that shard is invalidated and the shard reconnects; no prior levels are published while invalid. MEXC snapshot failures and symbol-attributed subscription errors remain visible in per-symbol status.
- The service writes compressed raw WebSocket/REST event JSONL, one-minute paired observations, per-minute gzip book checkpoints, a SHA-256 checkpoint manifest, a heartbeat file, a run-start record, final per-symbol status and a run summary.
- Checkpoints are audit evidence, not trusted continuity anchors. Every scheduled run reacquires fresh exchange-native snapshots and rebuilds the books from a new sequence/version chain.
- Workflow `incremental-universe-capture.yml` is scheduled every 15 minutes for a 600-second observation window plus a 120-second recovery grace. Healthy, task-healthy shards retire at the observation deadline; only invalid shards remain active for recovery. GitHub scheduled execution is periodic and may be delayed; it is not a permanently resident daemon.
- The compact Actions evidence artifact is retained for seven days. The full one-minute paired-observation series, protocol/control events, checkpoints, per-symbol status, full summary and manifest are configured for daily GitHub Release archives. Raw WebSocket frames are excluded from durable releases and are available only in the explicit one-day diagnostic artifact.
- Deployment status: the first full-universe live operational acceptance passed on run `46551284607` (commit `e739e5a`). All 511 common contracts had valid books at completion on both venues; all 511 passed paired quality at least once; there were zero reconnects and zero terminal shard errors. Multi-run reliability and the first full daily Release archive upload remain separate verification items.


## First full-universe live incremental attempts — 2026-12-01

The first live runs exposed MEXC-specific operational limits; they are retained as failed evidence rather than described as successful deployment.

- Run 46532623301 (10-minute capture): Bitget initialized 511/511 symbols and applied 2,690,903 incremental updates with zero reconnects or integrity failures. MEXC initialized 510 snapshots and received 718,522 updates, but had 285 REST snapshot responses with code 510, zero recorded pongs, 52 socket connections/reconnect attempts, and terminal subscription timeouts. Operational acceptance failed.
- Run 46534096642 (3-minute push validation): Bitget initialized 511/511 and applied 838,950 updates, with 91 pongs and zero reconnects. MEXC initialized 457 snapshots, applied 500,931 updates and recorded 98 pongs, but 75 REST snapshot calls returned code 510; one shard encountered a stale lower version after the REST snapshot. Only 106 MEXC books remained valid at completion. Operational acceptance failed.
- The second attempt showed that MEXC heartbeat messages were working, but REST snapshot rate pressure and delayed pre-snapshot WebSocket versions still needed correction.

Corrections now in the current implementation:
1. One independent MEXC heartbeat task sends a ping every 15 seconds throughout subscription and REST snapshot synchronization; the reader tracks pong receipt and fails the shard after a 45-second pong timeout.
2. MEXC REST requests are serialized at 0.30-second minimum intervals (about 3.3 requests/second, below the official depth/depth_commits limit of 20 requests per 2 seconds). Application-level code-510 responses are retried with bounded backoff.
3. Any MEXC update whose version is less than or equal to the REST snapshot version is treated as already represented by that snapshot, regardless of its local receive timestamp. Updates newer than the snapshot must still be contiguous.
4. The documented MEXC 60-second idle-channel notice is recorded separately rather than automatically invalidating every symbol in a shard; actual socket termination, version gaps and freshness failures remain fail-closed.
5. The next full-universe run uses a six-minute push validation window; the scheduled workflow remains ten minutes every 15 minutes.

These fixes have unit coverage and must still pass live full-universe validation before the incremental service can be called operational.


Third full-universe attempt — run 46535105142 (6-minute capture):
- Bitget: 511/511 snapshots, 1,628,576 updates, 169 pongs, zero reconnects or integrity failures.
- MEXC: 511/511 REST snapshots, 61,682 updates and 112 pongs; REST code-510 failures were eliminated. However, 14 reconnects occurred across the 13 shards, including 13 simultaneous abrupt connection closures and one pong timeout. Only 162 MEXC books remained valid at completion, and only 357/511 contracts had a quality-passing paired observation. Operational acceptance still failed.
- This isolated the remaining bottleneck to MEXC WebSocket fan-out/subscription handling rather than REST snapshot rate limiting or Bitget reconstruction.

Further code-level diagnosis: the MEXC reader awaited a bounded queue write while all REST snapshots for a shard were fetched. The queue was not consumed until the entire shard snapshot loop completed. This created a backpressure path in which the reader could stop consuming WebSocket messages, including pong responses, while the socket remained active. This is consistent with the simultaneous closures and invalidation pattern; the artifact did not record queue high-water marks, so the exact close trigger remains an inference rather than a proven exchange-side cause.

Current correction: each MEXC symbol is now subscribed and snapshotted individually. The reader remains independent; buffered frames are drained after each snapshot, updates for already initialized symbols continue to be applied during REST I/O, and pre-snapshot frames are held per symbol until its snapshot version is known. Queue writes are non-blocking and an explicit queue-overflow error fails the shard. Queue draining is bounded to 2,000 frames per batch so a continuously active stream cannot starve the next REST snapshot or the outer observation loop. Per-shard maximum queue depth and pending-frame high-water marks are included in run metrics. The next live run must validate that this removes the MEXC disconnect/backpressure failure.


Fourth incremental-capture attempt — run 46537256537:
- The MEXC initialization path was changed from subscribe-all-then-snapshot-all to per-symbol subscribe/snapshot/reconcile. This reduces the time any not-yet-initialized symbol can generate buffered events and allows the reader to continue handling heartbeats while REST snapshots are fetched.
- Buffered deltas are reconciled against each symbol's REST snapshot version; updates for already initialized symbols continue to be applied while subsequent snapshots are fetched.
- Queue insertion is non-blocking. Queue overflow is an explicit terminal error, not a reader stall. Per-shard queue and pending-buffer high-water marks are recorded.
- Tests: 116 passed on the current main branch.
- Live result: pending; do not treat as deployed until the run artifact confirms 511/511 fresh valid books on both exchanges, full quality-pass symbol coverage, no terminal shard errors and sustained operation.


Fifth incremental-capture attempt — run 46538269689:
- Added a 2,000-frame bound to each MEXC queue-drain batch after identifying a second possible starvation path: a drain-until-empty loop could fail to return while updates arrived continuously.
- The current live run uses the per-symbol subscription/snapshot/reconciliation flow, non-blocking queue writes, and bounded drains.
- Latest test workflow: 116 passed. Public universe audit: success. Live acceptance: pending.


Sixth incremental-capture attempt — run 46538269689 (6-minute capture):
- Bitget: 511/511 snapshots, 1,558,732 updates, 169 pongs, zero reconnects or integrity failures.
- MEXC: 464 snapshots, 756,954 applied updates, 228 pongs, zero REST snapshot failures and zero code-510 retries. However, every shard reached the 100,000-frame queue limit; the terminal reason was mexc_depth_event_queue_overflow. Only 55 MEXC books remained valid and 361/511 symbols had a quality-passing paired observation. Operational acceptance failed.
- The 2,000-frame bounded-drain approach did not solve queue accumulation because the snapshot coroutine and queue consumer still competed for processing time while initialized symbols continued streaming.

Current correction on main (commit 238b5f2):
- Each MEXC shard now has a dedicated continuously running consumer task.
- WebSocket frames and snapshot-ready/snapshot-failed control markers share one FIFO queue, preserving event arrival order around REST snapshot synchronization.
- The consumer applies updates for initialized symbols while REST snapshots continue; only pre-snapshot frames for the currently initializing symbol are buffered.
- Snapshot control markers are enqueued without blocking on a dead consumer. Reader frames use non-blocking enqueue and explicit overflow failure.
- Latest tests: 116 passed. Live validation using this consumer architecture is pending; do not mark the pipeline operational yet.


Seventh incremental-capture attempt — run 46539519221:
- The continuous MEXC consumer fixed queue accumulation: maximum per-shard queue depth was 1,799 frames, not 100,000, and no queue overflow occurred.
- MEXC initialized 223 snapshots and applied 2,166,952 updates; 12 of 13 shards completed. One shard had an abrupt connection close without a close frame. The 6-minute push run was too short to initialize the complete 511-symbol MEXC side; only 207 books remained valid and 211 symbols had quality-passing paired observations.
- Bitget remained stable: 511/511 snapshots, 1,560,506 updates, zero reconnects and zero integrity failures.

Current throughput correction on main:
- PublicRestClient now reserves request start times under a thread lock but releases it during network I/O, allowing bounded concurrent requests without violating the shared rate ceiling.
- MEXC snapshot REST calls use an 8-request semaphore and a 0.11-second minimum request-start interval (less than 10 requests/second); WebSocket subscription pacing is 0.05 seconds.
- Push-triggered full-universe validation now runs for 600 seconds, matching the scheduled run duration.
- Full raw WebSocket frame journaling is opt-in via --record-raw-frames; default production capture stores protocol/control events, paired observations and hashed checkpoints rather than a 90+ MB wire-frame log.
- Latest tests: 117 passed. Live validation on commit b0ee0a4 is in progress; full operational acceptance remains pending.


Eighth incremental-capture attempt — run 46540741789 (10-minute capture):
- Bitget: 511/511 snapshots, 2,428,874 updates, zero reconnects or integrity failures.
- MEXC: 238 snapshots, 186 valid books at completion, 3,340,255 applied updates, 14 depth-commit recovery attempts (398 commit updates), 64 REST rate-limit retries, 6 snapshot failures and 6 reconnects. One shard's depth-commit response no longer contained the missing version range; fail-closed invalidation was correct. Quality-passing paired coverage was 221/511. Operational acceptance failed.
- Queue backpressure was mostly controlled (typical per-shard high-water around 1,600 frames); one shard reached 56,503 while handling a sequence gap and REST commit recovery.
- The 103 MB protocol journal revealed one remaining raw-frame writer on Bitget was not respecting the opt-in flag. That writer is now conditional too.

Current performance correction on main:
- Incremental book updates no longer sort both full sides and scan max/min on every frame. Best bid/ask are cached and updated incrementally; top-N trimming runs only when a side exceeds its configured level cap.
- MEXC REST request starts are now paced at 0.25 seconds (4 requests/second) with up to 8 in-flight requests, reducing rate-limit pressure while retaining parallelism.
- Latest unit test workflow on the optimized order-book state machine: 121 passed. A new full-universe live validation is pending.


## MEXC symbol-local recovery — 2026-12-01

- Commit `7e1064d` adds symbol-local resnapshot recovery. A MEXC version gap, stale/reordered frame, or previously invalid book now triggers a fresh REST depth snapshot for that symbol.
- The triggering WebSocket event is reconciled against the new snapshot version. If it is newer, the implementation applies a complete `depth_commits` chain only when the exact missing versions are present. If the bridge is not complete, it retries with another full snapshot.
- If bounded recovery is exhausted, only that symbol is quarantined and updates for it are suppressed during a 30-second retry cooldown. The healthy 39 other symbols on the same connection continue processing.
- Added tests for snapshot-covered events, contiguous post-snapshot updates, depth-commit bridging, retry after incomplete commit data, and symbol quarantine after exhausted recovery.
- GitHub Actions test run [46543970727](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46543970727) passed: **123 tests**.
- A 10-minute full-universe live validation on commit `7e1064d` is running as [46543970876](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46543970876). Operational acceptance remains pending until its evidence artifact shows full common-universe freshness and paired-quality coverage with no terminal shard failures.


## Ninth incremental-capture attempt — run 46543970876 (10-minute capture)

- Full common universe: 511/511 selected; no diagnostic subset.
- Bitget: 511 snapshots, 511 valid books, 507 fresh at completion, 2,579,171 incremental updates, zero reconnects, zero integrity failures.
- MEXC: 510 unique symbols received snapshots (541 snapshot events including resnapshots), 422 valid/fresh books at completion, 7,542,603 applied updates, three shard reconnects, zero REST rate-limit retries, zero snapshot failures and zero terminal shard errors.
- The symbol-local recovery logic handled 10 MEXC version-gap/invalid-book incidents. All 10 recovered successfully, with zero symbol-resnapshot failures. This confirms the per-symbol recovery change is working.
- Remaining failure: three MEXC connections closed without a close frame (shards 4, 9 and 10). Their shards were invalidated correctly, but there was insufficient time before the 10-minute observation deadline to resubscribe and reacquire all books. At completion, 89 MEXC books remained invalid because shard reconnect recovery was incomplete. A further symbol (GWEI) had not yet received its initial MEXC snapshot. Paired quality passed 3,950/5,110 scheduled rows and 510 unique symbols. The operational gate failed.
- Queue pressure was bounded relative to earlier attempts (per-shard high-water maximum 6,180 frames; no queue overflow). The key unresolved problem is recovery time after whole-shard disconnects, not the symbol-level version-gap path.
- Live run: https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46543970876. Artifact: exchange-convergence-incremental-capture-46543970876, retained with the run.

## Recovery-grace and acceptance-gate correction — 2026-12-01

- Added a default 120-second recovery grace after the 600-second paired-observation window. WebSocket streams remain active during the grace period so shards that reconnect near the observation deadline can finish reinitializing before final status is evaluated.
- Added a dedicated final acceptance paired sample (511 rows for a full-universe run) and per-symbol final paired-quality results.
- The operational gate now distinguishes state integrity/full-universe coverage from momentary observation eligibility. Every common symbol must have snapshots on both venues, valid book state at completion, at least one quality-passing pair during the run, and no terminal shard errors. The strict 120-second book-age and 60-second corrected source-skew rules still apply to every observation; a quiet symbol may have a failing final row while remaining sequence-valid, and that status is visible rather than hidden.
- End-of-run fresh-book counts and final pair-quality failures are reported separately for transparency.
- Workflow timeout increased to 45 minutes for manual diagnostic runs up to the configured capture duration plus recovery grace. Scheduled runs retain a 600-second observation period and 120-second recovery grace.
- New helper tests exercise the explicit operational-gate criteria; the latest test run after this change is pending.


## Consolidated live paper action runner — 2026-12-01

- Replaced the former capture-only workflow display with one prominent **🚦 LIVE PAPER SIMULATION — ACTION RUNNER** workflow. It runs on the existing 15-minute schedule and supports manual `workflow_dispatch` runs with capture duration, recovery grace and opt-in raw-frame diagnostics.
- The serialized pipeline now restores durable paper state, captures the full common Bitget–MEXC universe, builds the shadow candidate ledger, runs a paper-cycle heartbeat, persists the append-only event ledger and portfolio snapshot to the `paper-state` branch, and uploads 30-day artifacts plus a daily Release evidence bundle.
- Added `paper_cycle.py` and regression tests. Each cycle records observed quality-pass counts, diagnostic candidates, activation blockers and an idempotent run identifier. The portfolio heartbeat starts at 10 USDT and carries forward capital/equity/peak/drawdown state without inventing fills or PnL.
- **Historical activation boundary at this implementation commit:** the runner initially provided an observation/accounting heartbeat only. Current main subsequently integrated the candidate-specific `AuthorizedPairEntry` path. Its independent forecast, executable paired-fill, funding, friction and risk checks remain mandatory; rolling multi-day reliability is telemetry rather than a global entry gate. No real orders or private endpoints were introduced.
- Initial validation runs were launched on the implementation commits. Their final CI and live-run outcomes must be recorded before calling this deployment fully accepted. A successful heartbeat does not establish strategy profitability or an open simulated position.
- Operating guide: [docs/LIVE_PAPER_ACTION_RUNNER.md](docs/LIVE_PAPER_ACTION_RUNNER.md).


## Background research acceleration — 2026-12-01

- Added a separate hourly/manual **🧪 CONVERGENCE RESEARCH — BACKGROUND WORKER**, independent of the 15-minute foreground paper runner.
- Foreground cycles now idempotently append quality-passing paired spread observations to the persistent `paper-state/research_observations.jsonl` history.
- The background worker evaluates matured forward convergence outcomes at 1h, 4h, 12h, 24h, 3d and 7d, reporting sample maturity, descriptive convergence fraction, adverse expansion fraction and median relative spread change.
- Timestamp matching uses binary search to keep horizon evaluation efficient as the observation history grows. The worker publishes an artifact and never mutates the portfolio or authorizes entries.
- This moves observation accumulation and exploratory event-study analysis into an independent background process. It does **not** claim the remaining hard gates are solved: independent holdout/calibration, contract-identity anomaly quarantine, executable depth/legging replay, verified fee/funding/transfer costs and the existing authorization object remain mandatory for actual strategy entries.
- Operating guide: [docs/BACKGROUND_RESEARCH.md](docs/BACKGROUND_RESEARCH.md).
- Validation of the newly added worker and the next integrated foreground cycle is pending CI/Actions results.


## Automated research workstreams — 2026-12-01

- Added `funding_capture.py`: public Bitget V3 and MEXC historical funding ingestion, per-contract error accounting, no zero imputation, and idempotent persistence by venue/symbol/settlement timestamp.
- Added `execution_research.py`: $10-per-leg full-depth entry and exact-quantity immediate exit walk, using public contract taker fee metadata for both sides. Extreme Bitget/MEXC mid-price ratios outside [0.5, 2.0] are quarantined to catch likely contract identity or price-scale anomalies such as the previously observed CAT mismatch.
- Added **🧰 MARKET MICROSTRUCTURE — BACKGROUND RESEARCH**, scheduled hourly, triggered after foreground runner completion, and manually triggerable. It captures full-universe depth, fee metadata, funding history and execution-cost diagnostics; persists funding and latest research reports on the dedicated `research-state` branch; uploads 30-day evidence.
- Added tests for both venue funding response schemas, missing funding data, executable depth/fee calculations, stale books and price-scale anomaly quarantine.
- Latest test run before final documentation changes: 153 passed; the earlier execution-cost test failure was traced to an invalid tuple unpack and corrected. Latest main commit CI still needs final verification.
- **Activation boundary unchanged:** the new automation accelerates data collection and execution-cost measurement, but it does not yet create production-authorized paper positions. The event study is descriptive; future funding, transfer/capital opportunity costs and sequential-leg risk remain unvalidated. No gate was bypassed, and no private endpoints or real orders are used.
- Operating guide: [docs/MARKET_MICROSTRUCTURE_RESEARCH.md](docs/MARKET_MICROSTRUCTURE_RESEARCH.md).



## Completion plan and operating-schedule correction — 2026-12-01

- Added [docs/COMPLETION_PLAN.md](docs/COMPLETION_PLAN.md), a dependency-ordered completion plan with explicit operational, data, forecast, execution, funding/capital, portfolio-ledger and integrated paper-activation gates.
- Corrected the foreground action runner to the intended 15-minute schedule and removed source-push triggering. Code pushes continue to run the separate lint/test workflow; manual dispatch remains available. This avoids launching overlapping long capture cycles during rapid source commits.
- Updated README to match the operating schedule and explain the separation between the single foreground runner, CI and manual-only diagnostics.
- Repository audit: the latest documented incremental full-universe attempt still failed final acceptance after MEXC shard disconnects. The subsequent recovery-grace/final-sample implementation requires a new passing live artifact and repeated scheduled confirmation.
- The current paper cycle still does not activate entries merely because its heartbeat succeeds. Candidate authorization remains dependent on independent chronological forecast validation, fresh paired execution books, complete entry/exit cost evidence, funding/capital reconciliation and sequential-leg risk.
- Latest observed CI run before this documentation/schedule commit: test run 46647603082 (run #612) completed successfully on commit 7c1e6ea6. Foreground push-triggered runs 46647461867 (#207) and 46647603016 (#208) were respectively in progress and pending at inspection; they are legacy runs already queued before the push trigger was removed and are not scheduled acceptance evidence.
- A configuration/code consistency check remains required: `config/research.yaml` declares a zero minimum expected-profit hurdle, while the portfolio execution module declares a 0.01 USDT minimum. Reconcile this explicitly before strategy activation; the effective gate must be positive and identical across configuration, authorization and tests.
- No strategy thresholds were relaxed, no simulated fills were fabricated, and no exchange account or live-trading capability was changed.

## Clock-calibration and profitability-gate hardening — 2026-12-01

- Fixed the candidate authorization path so missing or malformed Bitget/MEXC clock offsets and uncertainty values block entry instead of silently defaulting to zero.
- Applied clock-calibration uncertainty conservatively to corrected paired timestamp skew for both entry authorization and paper exit booking. The same explicit calibration parser is used for entry and exit.
- Added regression coverage for absent/malformed venue calibrations and uncertainty-adjusted timestamp skew.
- Aligned `config/research.yaml` minimum expected net profit to **0.01 USDT**, matching `portfolio_execution.MINIMUM_NET_PROFIT_USDT`.
- The first CI attempts after the change exposed three stale `SimpleNamespace` exit-plan fixtures that lacked the newly required uncertainty fields. Updated those fixtures; this was a test-fixture compatibility issue, not a reason to weaken the production gate.
- Final CI on commit `ef07257`: lint passed and **226 tests passed**. Run [46649439355](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46649439355) succeeded.
- The 15-minute cron is now configured, but the full foreground pipeline has at least 600 seconds of observation, up to 120 seconds of recovery and a further 300-second depth capture before research/accounting work. Treat 15 minutes as the scheduled trigger cadence, not a guaranteed completed-cycle cadence. Measure actual start gaps and keep the serialized state writer.
- At this historical 2026-12-01 snapshot, strategy entries remained blocked. Current main again requires independent forecast validation, positive expected net P&L after full modeled frictions, execution, funding/capital and portfolio-state authorization.

## Latest integrated live-paper evidence — run #206 — 2026-12-01

- Run [46645116640](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46645116640) completed every foreground pipeline step successfully and published its evidence bundle.
- Incremental capture selected the full 511-contract common universe. Both venues ended with 511 valid books; 509 unique symbols had at least one quality-passing paired observation (1,206 quality-pass rows). No reconnects or integrity failures were recorded. The current 20-pair operational minimum is too weak to certify per-symbol coverage; the two symbols without any passing observation must be explicitly identified and quarantined or the gate strengthened.
- Depth capture covered all 511 pairs with 1,512/1,519 paired-depth observations passing. Seven candidate books were refreshed and all seven passed quality. Funding capture completed all 511 pairs, including 511 current funding records per venue, with zero errors.
- The 24-hour forecast is validated: 51 independent training blocks, 22 independent holdout blocks, 487 training assets, 493 holdout assets, calibration error 0.0096, and holdout Brier 0.2295 versus the 0.2397 training-base-rate benchmark. Four forecasts were emitted: AXIS, EVAA, INJ and RUNE.
- The integrated paper decision was `NO_TRADE`; no position opened, the ledger remained at 10 USDT equity with zero drawdown, and strategy entries remained disabled.
- Historical #206 blocker (2026-12-01): the earlier paper runner still used multi-day reliability as a global entry gate. Current main has separated that infrastructure-quality metric from candidate authorization; candidate-specific evidence controls remain intact.
- Candidate authorization diagnostics were not produced in that historical run. Current main now evaluates candidates before the multi-day reliability threshold is fully accumulated; full-cost profitability and paired execution still must be proven per candidate.

## State-branch concurrency finding — 2026-12-01

- Legacy push-triggered run [#207](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46647461867) failed closed while persisting both `research-state` and `paper-state`: the branch head had advanced after that run restored its base SHA. It did not overwrite newer state; it published its evidence artifact and then refused the stale writes.
- The successful run #206 had already advanced both state branches. This confirms that overlapping legacy runs could restore the same old base and collide at persistence, even though stale-overwrite protection prevented corruption.
- The current main workflow now has a dedicated job-level `exchange-convergence-state-writer-v3` concurrency group in addition to the workflow-level lock. Verify that a new run on current main restores state only after acquiring this lock and completes both state writes. Do not remove the stale-SHA guard.
- Legacy run #208, created before the push trigger was removed and before the latest state-writer workflow change, was still running at inspection. Treat it as legacy evidence, not proof of the current-main serialization fix.
- CI after the latest documentation updates: runs #627 and #628 succeeded; the code validation run #624 reported 226 passing tests and a clean linter.