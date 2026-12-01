# Project status

**As of:** 2026-12-01 (two accepted full-universe captures; first daily Release archive published)

## Paper-simulation readiness — blocked

**Configured paper capital:** 10 USDT total, split 5 USDT per venue; 2x leverage per leg; target 10 USDT notional per leg (20 USDT gross). This matches the user's most recent comparable live paper simulation baseline. Capital configuration is not entry authorization.

**No strategy-level live paper simulation is currently running.** The 15-minute GitHub Actions workflow is a public-data capture job, not a strategy runner; the `PaperLedger` is a library with no exchange connectivity. Two successful 600-second captures do not authorize strategy entries. No validated convergence forecast/event-study model or independent chronological holdout exists, so the existing fail-closed profitability gate cannot produce a production-quality authorization.

Before enabling strategy-level paper positions, complete and evidence: validated convergence probabilities on an untouched chronological holdout; empirical target-notional liquidity and fee calibration; paired executable entry/exit simulation with partial/sequential fills and legging-risk handling; independent funding ingestion/reconciliation; simulated cross-venue capital-transfer state; full net equity/drawdown/cost reporting; and multi-day scheduled-capture reliability plus gap monitoring. Keep entries blocked while any item is missing. Do not weaken the gate or substitute zero/optimistic assumptions for missing inputs.

## Completed
- Public unauthenticated Bitget and MEXC market-data adapters; no private trading endpoints.
- Independent full contract inventories, per-venue qualification and canonical shared-universe intersection.
- Separate MEXC country-aware availability overlay.
- Full-universe BBO and multi-level depth capture workflows.
- One-minute paired screening observations with 120-second book-age and 60-second source-skew tolerances; failed observations remain flagged.
- MEXC contract-count to base-asset quantity normalization.
- Strict Bitget UTA v3 and MEXC incremental depth-frame parsers plus a deterministic, fail-closed state engine using Bitget seq/pseq and MEXC version continuity; absolute quantity replacement; zero-quantity deletion; malformed/crossed/empty-book rejection; invalidation and snapshot recovery.
- Sharded incremental full-universe capture service and scheduled workflow are implemented. They rebuild the common universe, reconstruct books on 40-symbol shards, use a dedicated MEXC event consumer, symbol-level MEXC resnapshot recovery, shard reconnects, one-minute paired observations, compressed journals, SHA-256 checkpoints, heartbeat/status artifacts and a 120-second post-observation recovery grace.
- After the 600-second observation period, healthy shards retire cleanly only when their market-data and heartbeat/consumer tasks remain healthy; invalid shards alone stay active for the bounded recovery grace. The first full-universe validation passed once with 511/511 valid books on both venues.
- Fail-closed cumulative round-trip profitability gate with explicit entry/exit fees, mid-relative VWAP shortfall, signed funding, transfer fees, capital opportunity cost, execution delay, capital lockup, cancel/replace costs, legging risk, emergency-exit reserve, model-uncertainty reserve and other costs.
- The gate requires an out-of-sample-validated probability-weighted forecast with model/holdout IDs, a SHA-256 validation-report digest, a strictly chronological training/holdout split, holdout sample count, validated-at timestamp, probability-calibration error below a predeclared ceiling, profitable and adverse scenarios, and scenario probabilities summing to one. The validation evidence is persisted in every authorized paper-entry event. It enforces 15-second local book-receipt age and 10-second clock-corrected source-timestamp skew. Expected net profit must strictly exceed the configured hurdle.
- Append-only paper ledger accepts only a validated `AuthorizedPairEntry` for entry and records matched `paper_exit` events for full two-leg closes. Exit requires fresh synchronized books, reversed order sides and exact matched base quantities; realized gross/net PnL, entry/exit fees, signed funding cash flow and additional costs are persisted. Open and closed positions are reconstructed from the event log after restart. It has no exchange connectivity.
- Unit tests cover authorized entry, close/restart reconciliation, rejection of raw fills, wrong-side or mismatched-quantity exits, duplicate closes, and reopening after closure, alongside the existing forecast, fee, funding, timestamp and profitability-gate cases.
- GitHub Actions workflows for tests, full-universe inventory audit, BBO capture, depth capture and the isolated one-symbol incremental-depth canary.

## Live shadow-observation stage — deployed, first run pending verification\n\n- Every scheduled full-universe capture now runs a fail-closed shadow observer over the one-minute paired-observation journal.\n- The observer records quality-passing signed spreads, freshness/skew metadata and the rich venue, and ranks the latest observations by absolute spread for diagnostics.\n- This is not a strategy-level paper simulator: it emits no forecast probabilities, simulates no fills, authorizes no entries and opens no paper positions. The profitability gate remains mandatory and blocked until independent forecast, execution, funding, transfer, capital and reliability evidence is complete.\n\n## Latest verified inventory audit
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
- Independent funding-event ingestion/reconciliation, sequential-leg execution simulation, legging-risk model and cross-venue capital-transfer state transitions. `book_exit` accepts a caller-supplied signed funding cash flow; it does not yet reconstruct funding payments from exchange history.
- Multi-run, multi-day reliability measurement, capture-gap monitoring and alerting. The first 600-second full-universe run passed once (run `46551284607`); repeated scheduled runs are required before sustained reliability can be claimed. GitHub Actions is periodic rather than a permanently resident process, and each run cold-starts from exchange-native snapshots.
- Additional live fault-injection and naturally occurring incident evidence for MEXC symbol-local and whole-shard recovery. The recovery paths are implemented and covered by tests; run `46543970876` recovered 10 symbol-level incidents, while run `46551284607` required no resnapshots or reconnects.
- Empirically calibrated liquidity, turnover, target-notional depth and fee assumptions.
- Historical universe membership for expired/delisted instruments.
- The actual convergence forecast/event-study model and evidence required to generate validated forecasts across 1h, 4h, 12h, 24h, 3d and 7d.
- Historical backtest with an independent chronological holdout and event-driven portfolio equity/drawdown reports. The paper ledger supports authorized entry/close persistence, but no validated convergence forecast or historical performance result exists.
- Multi-day reliability, capture-gap monitoring and alerting remain open. Two full-universe 600-second captures have passed (runs `46551284607` and `46552901378`), but repeated daily/scheduled runs are still needed before sustained reliability can be claimed.
- The first daily GitHub Release archive has been published and verified as an uploaded 6,972,151-byte ZIP: [capture-2026-12-01](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/releases/tag/capture-2026-12-01). The release asset for run `46552901378` contains the full capture output plus compact evidence; its workflow publication step passed. The duplicate compact Actions artifact is retained for seven days.

## Critical limitation
The profitability gate is enforced at the paper-entry ledger boundary: raw modeled fills cannot be booked. The append-only ledger now supports authorized entries, fully matched two-leg exits, restart reconstruction and realized fee/funding reconciliation. Paper exits now require callers to supply signed funding cash flow and additional costs explicitly; omitted values cannot silently default to zero. Independent funding-history reconciliation and cross-venue capital-transfer accounting remain unbuilt. No validated convergence forecast currently exists, so no opportunity can yet be authorized through a production research workflow. No profitability claim is established. The incremental capture service has passed two complete 511-contract live acceptance runs, and the first daily full-evidence Release archive has been uploaded successfully. Multi-day reliability and capture-gap monitoring remain unproven. The gate requires every common symbol to have a successful snapshot on both venues, valid book state at completion, at least one quality-passing paired observation during the run, and no terminal shard errors. End-of-run freshness and final pair-quality failures are reported separately; quiet unchanged books are not discarded solely because their last delta is older than 120 seconds.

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
- **Important activation boundary:** this is the operational scheduled/manual runner and durable observation/accounting heartbeat. It does not yet execute strategy entries. Independent chronological forecast validation, executable paired-fill and friction modelling, funding/transfer reconciliation and the separate `AuthorizedPairEntry` object remain mandatory. No gate was weakened; no private endpoints, real orders, transfers or testnet actions were introduced.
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
