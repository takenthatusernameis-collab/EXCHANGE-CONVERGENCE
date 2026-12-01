# API and data-feasibility findings

**Research checked:** 2026-11-30. Findings are based on current public exchange documentation and should be rechecked whenever adapters are changed. Live response validation is performed by GitHub Actions.

## Strategy universe boundary

The research universe is the full set of USDT-quoted, USDT-settled linear perpetuals on each venue, followed by their intersection. The system must not construct this universe from a preselected list, top-volume ranking or diagnostic sample.

The inventory pipeline has three outputs:
1. The complete contract catalog returned by each venue endpoint.
2. The qualifying USDT-linear perpetual subset on each venue, retaining status and non-qualification reasons.
3. The common intersection of qualifying contracts on both venues.

The Bitget adapter queries its complete USDT-FUTURES product catalog. The MEXC adapter queries the broader legacy /api/v1/contract/detail catalog for universe membership and separately calls /api/v1/contract/detail/country as an availability/configuration overlay. A live audit returned 1,179 MEXC global catalog rows and 702 country-overlay rows; 477 global catalog symbols were absent from the country overlay, while none of the country-overlay symbols was absent from the global catalog. The reason for this difference is not assumed; both responses are preserved separately so a region-specific or API-availability view cannot silently shrink the broad candidate universe. Non-USDT or non-linear products are retained in the MEXC source inventory and excluded only from the strategy-qualified set. Bitget's selected product endpoint is explicitly the USDT-FUTURES catalog; this project is not claiming to enumerate Bitget's separate COIN-FUTURES or USDC-FUTURES catalogs.

A contract remains in the source inventory even when paused, offline, delivery-only, hidden, API-restricted, malformed or unmatched. Such fields affect qualification or current observability, not source-inventory membership. Ambiguous canonical matches are quarantined. No top-N or turnover filter can truncate the common-universe dataset.

## Bitget

- **Contract metadata:** GET /api/v2/mix/market/contracts?productType=USDT-FUTURES. The response contains baseCoin, quoteCoin, supportMarginCoins, minTradeNum, sizeMultiplier, priceEndStep, pricePlace, symbolType, minTradeUSDT, symbolStatus, makerFeeRate and takerFeeRate. The source catalog is the venue's USDT-FUTURES product group.
- **All tickers:** GET /api/v2/mix/market/tickers?productType=USDT-FUTURES. The parser uses bidPr, askPr, bidSz, askSz, quoteVolume and ts.
- **Merged depth REST:** GET /api/v2/mix/market/merge-depth with productType, symbol, precision=scale0 and a requested limit. For USDT-M futures, depth quantities are base-asset quantities.
- **Classic v2 WebSocket depth:** the existing collector uses the Classic v2 `books15` 15-level snapshot channel with `instType=USDT-FUTURES`, `channel=books15`, `instId=symbol`, sharded into 40-symbol connections. The live incremental migration is separate and uses UTA v3 `topic=books` with `seq/pseq`; do not assume Classic v2 and UTA v3 subscription or payload schemas are interchangeable.
- **Historical depth:** the Bitget market-depth documentation points to the Data Download Center for historical futures depth downloads. Availability, format, symbol coverage and retention still require independent verification.

## MEXC

- **Broad contract catalog:** GET /api/v1/contract/detail. This is the source inventory used to construct the common strategy universe; a live audit returned 1,179 rows.
- **Country-aware contract overlay:** GET /api/v1/contract/detail/country. Current documentation lists fields including baseCoin, quoteCoin, settleCoin, futureType (1 perpetual, 2 delivery), contractSize, priceUnit, volUnit, minVol, fees, state, apiAllowed, isHidden and other market-configuration fields. A live audit returned 702 rows. The country overlay is exported separately; 477 broad-catalog symbols were not returned by the country endpoint in that run. No reason for the difference is presumed.
- **Contract qualification:** USDT quote plus USDT settlement and futureType=1 is required for the current strategy's linear USDT-margined perp set. MEXC's API state and apiAllowed are retained separately; they do not automatically remove an asset from the broad source inventory.
- **All-contract REST tickers:** GET /api/v1/contract/ticker. The parser uses bid1, ask1, lastPrice, amount24 and timestamp where supplied. Incomplete per-symbol ticker rows are quarantined and reported rather than aborting the entire inventory.
- **BBO WebSocket:** the live test of the aggregate sub.tickers channel returned ticker rows without bid1/ask1 (63,454 rows quarantined in one run), so it is not used for executable BBO signals. The collector uses per-contract sub.ticker subscriptions instead; the parser consumes push.ticker frames with bid1/ask1 and the collector sends regular pings during the full subscription and capture window.
- **REST depth:** GET /api/v1/contract/depth/{symbol}. Each level's second element is contract volume; convert to base units using contractSize before comparing to Bitget depth. The third array element is order count, not volume.
- **Full-depth WebSocket:** sub.depth.full supports a selected depth limit of 5, 10 or 20 (20 by default). The collector subscribes at a conservative 110ms interval per contract and sends public heartbeat pings every 15 seconds, including while it is still subscribing the full universe; the documented futures socket disconnects if it receives no ping within one minute. MEXC's documented rs.sub.depth.full success acknowledgement is connection-level and contains no contract symbol, so the collector counts acknowledgement frames separately and uses actual per-symbol depth snapshot reception to measure asset coverage. Each MEXC level quantity is multiplied by that contract's contractSize.
- **Incremental depth:** MEXC also documents sub.depth incremental depth with a version field and REST snapshot/depth-commit recovery. Sequence/version-aware reconstruction is a subsequent engineering task; the current collector stores full-depth snapshots and does not claim an incremental book is sequence-verified.
- **Server time:** the public contract ping endpoint is used for clock calibration.

## Incremental order-book reconstruction protocol — verified 2026-11-30

The original production screening collector remains snapshot-only: Bitget Classic v2 books15 and MEXC sub.depth.full. A separate sharded live incremental pipeline has now been added in incremental_capture.py; it uses Bitget UTA v3 books with seq/pseq, separately from the Classic v2 collector, and MEXC sub.depth with strict version continuity. Full 511-contract live acceptance is still pending.

### Bitget: keep Classic v2 and UTA v3 as separate protocols

- The existing repository collector uses the Classic v2 public socket `wss://ws.bitget.com/v2/ws/public` with `instType=USDT-FUTURES`, `channel=books15` and `instId`. The documented Classic v2 depth channel used by the current collector is a repeated 15-level snapshot; its successful 511-symbol capture does not establish incremental reconstruction.
- The recommended incremental feed is the current UTA v3 public depth channel on the same public WebSocket domain, using `instType=usdt-futures`, `topic=books` and `symbol`. Its first push is a full snapshot and subsequent pushes are incremental updates. Do not mix the UTA `topic/symbol` message schema with the Classic `channel/instId` schema.
- UTA v3 depth frames contain `seq` and `pseq`. The snapshot's `seq` must lie within the inclusive `[pseq, seq]` range of the first incremental update received after it. Thereafter, the previous update's `seq` must equal the next update's `pseq`, and `seq` must increase. A mismatch, reset, reconnect or uncertain ordering invalidates the book and requires a fresh WebSocket snapshot.
- Bitget removed the depth `checksum` field from UTA `books`/related channels on 2026-05-19. The current UTA integrity mechanism is sequence continuity, not CRC32. Do not apply an older CRC32 implementation to the current UTA stream.
- Do not seed a UTA sequence-verified book from an unrelated Classic v2 REST snapshot unless Bitget documents a shared sequence domain. Initialize from the UTA WebSocket snapshot itself; after reconnect, resubscribe and wait for a fresh snapshot before publication.
- The existing Classic v2 snapshot collector remains intact. The separate UTA v3 incremental capture service uses 40-symbol shards (below Bitget's official recommendation of fewer than 50 subscriptions per connection) and has a bounded reconnect policy.

### MEXC futures

- The documented incremental channel is `sub.depth` / `push.depth`; `sub.depth.full` is the current snapshot-only collector channel.
- The public REST `GET /api/v1/contract/depth/{symbol}` endpoint provides a full depth snapshot with a `version`. Incremental WebSocket events carry a version and absolute quantity at each price. A quantity of zero removes that price level.
- MEXC's documented maintenance procedure requires each accepted incremental event's version to equal the previous accepted version plus one. A gap or discontinuity requires reinitialization; continuing to apply later updates would create an unverified book. The docs also describe `GET /api/v1/contract/depth_commits/{symbol}/{limit}` for recent versioned depth commits.
- Reconnects, missing versions, malformed levels, crossed books or invalid snapshots invalidate the affected book. The live service buffers updates while REST snapshots are acquired, filters events already covered by the snapshot version, and applies only contiguous updates. A complete public depth_commits chain is used for recoverable gaps; otherwise the whole shard is invalidated and reinitialized.

### Cross-venue publication invariant

- Maintain independent local-book state and integrity status for every venue/symbol pair. Never compare sequence or version numbers across exchanges.
- A paired book is publishable only when both venue books are independently initialized, integrity-verified, uncrossed, fresh under the selected screening or execution policy, and timestamp-compatible.
- On any gap, sequence/version failure, reconnect, or invalid update, invalidate only the affected venue/symbol book, retain the raw event and reason, and suppress paired observations until recovery. Do not silently fall back to a last-known book for execution.
- Preserve the existing separation: 120-second age / 60-second skew is screening-only; 15-second age / 10-second corrected skew remains the stricter initial execution gate.

Official protocol references:
- Bitget UTA v3 depth channel and `seq/pseq` semantics: https://www.bitget.com/legacy-docs/uta/websocket/public/Order-Book-Channel
- Bitget UTA changelog (checksum removal): https://www.bitget.com/docs/uta/changelog/2026-05
- Bitget Classic v2 / UTA migration guide: https://www.bitget.com/docs/classic/uta-api-upgrade-guide
- MEXC futures incremental depth and recovery: https://mexcdevelop.github.io/apidocs/contract_v1_en/

## Low-frequency screening policy

This strategy is not designed for high-frequency execution. Initial screening defaults are:
- Paired screening observation cadence: 60 seconds per underlying.
- Maximum screening book age: 120 seconds.
- Maximum cross-venue source timestamp skew: 60 seconds.
- Observations outside these tolerances remain recorded with failure flags, rather than silently removed from inventories or raw data.
- Delivery latency, local receipt-time skew, source-time skew and age of an unchanged last-known book are distinct metrics.

These settings govern discovery and descriptive convergence research only. They are not fill assumptions. Before a simulated entry or exit, the system must request or receive a fresh paired executable-book view; initial execution-time maximums are 15 seconds of book age per venue and 10 seconds of pair timestamp skew. A failed gate means no simulated fill.

Do not assume the largest divergences converge in seconds or minutes. Estimate partial/full convergence and adverse divergence across hours and days (initial study horizons: 1h, 4h, 12h, 24h, 3d and 7d). These are measured research horizons, not hard-coded exit times.

## Current collector behavior and audit outputs

- all_exchange_contract_inventory.csv: every parsed contract record returned by the broad Bitget/MEXC membership endpoints, including MEXC country-overlay presence/status, product qualification, native symbol, economics, size increments, fees and common-counterpart mapping.
- mexc_country_contract_inventory.csv: the separate MEXC country-aware availability overlay.
- qualifying_perpetual_inventory.csv: all qualifying USDT-linear perpetuals per venue before intersection.
- common_universe.csv: the full intersection; paused/API-restricted assets remain listed.
- unmatched_and_quarantined.csv: qualifying venue-only and ambiguous canonical identities.
- market_snapshot.csv: all common contracts with available paired ticker data.
- venue_contract_inventory.csv: depth-capture copy of both contract inventories and current common-match status.
- paired_depth_observations.jsonl: at-most-once-per-interval screening observations; not independent trade fills.
- depth_snapshots.jsonl and raw_depth_events.jsonl: repeated full-depth snapshot messages and raw WebSocket events.
- summary.json: total inventory, qualifying counts, intersection counts, subscription acknowledgements, data coverage and quality distributions.

The default depth capture subscribes to the entire current common universe. A positive --max-symbols value is diagnostic top-N only and must be clearly labelled in its artifact. The common universe and source inventories remain complete in either mode. The depth artifact also carries the broad MEXC inventory and its separate country-aware overlay.

## Live inventory audit — 2026-11-30

- Bitget USDT-FUTURES contract inventory: 902; qualifying USDT-linear perpetuals: 902.
- MEXC broad contract inventory: 1,179; qualifying USDT-linear perpetuals: 1,097.
- MEXC country-aware overlay: 702; broad-catalog symbols absent from that overlay: 477.
- Shared qualifying common universe: 511; unmatched qualifying Bitget: 391; unmatched qualifying MEXC: 586; ambiguous identities: 0.
- All 511 common contracts had usable paired ticker rows in that snapshot. Nine additional MEXC ticker rows elsewhere in the full global ticker feed lacked bid1 and were quarantined from ticker-spread calculations only; their contracts remain in source inventory.
- With a 60-second source-time skew tolerance, 0 of the 511 common pairs exceeded the threshold; median source-timestamp skew was 1,732 ms and median local response receipt skew was 611 ms.

## Verified full-universe live captures — 2026-11-30

The following GitHub Actions artifacts were inspected, not inferred from job success alone:

- **Multi-level depth run 46507098451** (commit `de2671d`): selected all 511 common contracts. Bitget produced 468,854 full-depth snapshots and MEXC 76,404; both venues produced snapshots for all 511 symbols. The collector recorded 511 MEXC connection-level ACK frames and zero subscription-error frames. It recorded two transient MEXC connection errors; despite these, every symbol had paired coverage. There were 2,044 paired one-minute observations (four per symbol), of which 2,043 passed quality checks. The sole failure was CLANKER: Bitget's last book was 75,085 ms old and the pair's source timestamp skew was 74,052 ms, exceeding the 60,000 ms screen-skew tolerance. The observation remains in the output with an explicit failure reason. Median Bitget/MEXC book ages were 1,924/2,041 ms; median source skew was 1,301 ms. This validates heartbeat handling and subscription/snapshot coverage, not persistent book reconstruction.
- **BBO run 46508167424** (commit `b3eb238`): selected and paired all 511 common contracts. It recorded 2,555 paired one-minute observations (five per symbol), all passing quality checks. Bitget delivered 1,433,186 ticker updates and MEXC 55,289. Median quote ages were 100 ms (Bitget) and 1,872 ms (MEXC); median clock-corrected source skew was 2,870 ms and median local receive skew was 433 ms. Two MEXC BTC ticker frames were rejected because bid1 exceeded ask1 by 0.5; the same symbol still had valid updates and remained covered. Per-symbol MEXC ticker update counts ranged from 97 to 120 during the five-minute capture. The collector used one MEXC connection with 511 per-contract subscriptions and sent heartbeats throughout the capture.
- **Inventory audit** run 46507073584 (commit `c017c14`) and later full-depth artifact independently confirm the 902/1,179 source inventory counts, 902/1,097 qualifying sets and 511-symbol intersection.

The two capture artifacts are short forward observations. They do not prove historical convergence, profitability, stable long-duration coverage, target-size execution or sequence-correct local books. The single depth quality failure and two rejected crossed BBO frames are retained as explicit quality findings, not hidden by reporting only successful observations.

## Important limits

- These APIs are current listings, not historical listing archives. They cannot by themselves reconstruct past expired/delisted instruments.
- A failed subscription is a coverage failure for that symbol, not a reason to remove the contract from the common universe.
- The first 511-contract depth run had a heartbeat scheduling defect: it completed all 511 Bitget subscriptions and collected 439,333 Bitget snapshots, but the MEXC socket reconnected eight times before any MEXC depth snapshot arrived. The collector was changed to ping every 15 seconds during subscription warm-up and capture, and to count MEXC's symbol-less acknowledgement frames correctly. Full paired coverage was subsequently verified in run 46507098451: all 511 symbols had snapshots from both venues and there were zero subscription-error frames. Two transient connection errors occurred, but reconnect/recovery preserved symbol coverage. One paired screening observation was retained and flagged for source skew above tolerance.
- Current depth collection stores repeated snapshots, not a sequence-verified local book across incremental updates.
- The system has not yet calibrated minimum turnover or target-notional depth thresholds. Do not invent them.
- No strategy profitability is established by a short live-data capture. Historical fills cannot be validated without suitable historical paired order-book evidence or forward paper measurement.

## Official sources

- Bitget Classic futures market endpoints: https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market
- Bitget Classic v2 / UTA migration guide: https://www.bitget.com/docs/classic/uta-api-upgrade-guide
- Bitget depth channel documentation: https://www.bitget.cloud/docs/uta/websocket/public/Order-Book-Channel
- Bitget data download center: https://www.bitget.com/legacy-docs/uta/data-download-center
- MEXC current contract info: https://www.mexc.io/api-docs/futures/market-endpoints/get-contract-info
- MEXC legacy public contract API and WebSocket channels: https://mexcdevelop.github.io/apidocs/contract_v1_en/
- MEXC ticker: https://www.mexc.io/api-docs/futures/market-endpoints/get-ticker-contract-market-data
- MEXC order-book depth: https://www.mexc.io/api-docs/futures/market-endpoints/get-contract-order-book-depth


## Incremental reconstruction implementation checkpoint — 2026-11-30

The repository now contains a pure, deterministic state machine in `src/exchange_convergence/orderbook.py` and strict protocol parsers in `src/exchange_convergence/depth_protocols.py`. They are intentionally not yet wired into either live WebSocket collector. This separation allows message decoding and integrity rules to be tested without network timing or exchange availability obscuring correctness.

### Implemented state-machine guarantees

- One independent instance per exchange/symbol; no sequence values are compared across venues.
- Snapshot replaces all prior levels; it never merges with a prior possibly stale book.
- Price levels retain their original price and quantity strings to preserve the raw feed representation in the audit trail.
- Updates use absolute quantities. A positive quantity replaces the level; zero deletes it.
- Bitget UTA v3 requires `seq` and `pseq`: the first update must bridge the snapshot sequence within the documented inclusive interval; subsequent updates require exact previous-`seq` to next-`pseq` continuity.
- MEXC requires a versioned snapshot and accepts only the immediately following version for each update.
- Missing, repeated, skipped or out-of-order MEXC versions invalidate the book.
- Empty, crossed, locked, duplicate-price, malformed, non-finite, zero/negative-price and negative-quantity states are rejected.
- Invalidation clears all local levels. No stale book can be returned by the publication method.
- MEXC contract-count quantities are converted to base units only when producing the normalized immutable `OrderBook`; native raw quantities remain the state-machine input.

The tests cover snapshot initialization, Bitget first-update bridging and subsequent sequence continuity, sequence gaps, absolute replacement, zero deletion, MEXC version gaps, quantity normalization, malformed/crossed snapshots, recovery by a new snapshot, strict Bitget UTA and MEXC frame parsing, rejection of Classic-vs-UTA schema mixing, REST snapshot parsing, acknowledgements, heartbeat responses, subscription errors, depth-commit sorting and contiguous gap-bridge selection. The latest GitHub Actions test run [46535119977](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46535119977) passed: 115 tests.

### Refined next implementation sequence

1. **Protocol-boundary adapters:** completed as a tested first pass in `depth_protocols.py`; Bitget UTA v3 and MEXC live-frame compatibility is being checked by the single-symbol canary. Preserve raw decimal text, timestamps, `seq/pseq` or version, and native quantities. Treat subscription errors, unexpected channel names and malformed payloads as explicit failures.
2. **Bitget live canary before broad rollout:** use the UTA v3 public endpoint `wss://ws.bitget.com/v3/ws/public` with `instType=usdt-futures/topic=books/symbol`; the previous v2 endpoint rejected this UTA subscription. The existing Classic v2 `books15` collector remains unchanged. Verified by run [46522772436](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46522772436): 1,149 Bitget updates over 60 seconds; final reconstructed best bid/ask matched the independent REST ticker exactly (0 bps on both sides).
3. **MEXC snapshot synchronization:** the single-symbol canary subscribes to `sub.depth`, buffers events while fetching the REST depth snapshot, discards buffered events already covered by the snapshot version, and applies only contiguous versions. On a gap it requests public `depth_commits`, sorts and validates the exact missing version chain, and fails closed if any version is absent. In run [46522772436](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46522772436), it applied 39,808 MEXC updates and successfully bridged one missing version using one public depth commit. The final reconstructed BBO matched the independent REST ticker exactly (0 bps on both sides). This is canary-level recovery only; it is not yet a production recovery controller.
4. **Recovery controller:** implemented at shard granularity in incremental_capture.py. Disconnects and integrity failures invalidate every book in the affected shard, then reconnect and reacquire fresh snapshots. Per-symbol subscription errors and snapshot failures remain quarantined. Further work: per-symbol resubscription without restarting healthy symbols.
5. **Journal and restart behavior:** implemented as per-run compressed raw JSONL journals, paired-observation JSONL, gzip checkpoints with schema metadata and SHA-256 manifests, plus run-start and heartbeat records. Scheduled runs intentionally cold-start from fresh exchange snapshots rather than resuming a possibly discontinuous checkpoint. Artifacts are retained for 90 days; indefinite external archival remains unconfigured.
6. **Canary-to-universe rollout:** the sharded full-universe service is implemented with a 40-symbol batch size, per-shard reconnect and per-symbol reporting. The first successful live full-universe run must now be inspected before treating this as deployed. If it fails, reduce to a diverse small batch, correct protocol/rate-limit issues, then restore full-universe capture.
7. **Independent BBO cross-check:** compare reconstructed best bid/ask with the separate ticker feed using aligned timestamps and explicit tolerances. Count missing, stale, crossed and discrepant frames; do not silently repair either source. Investigate discrepancies before marking a symbol validated.
8. **Long-duration observation:** only after integrity and coverage gates pass, run repeated low-frequency paired observations for multiple days. Track capture gaps and coverage by symbol, venue and hour. Keep the 120s/60s screening limits separate from 15s/10s execution freshness requirements.
9. **Research after data qualification:** build convergence event studies for 1h, 4h, 12h, 24h, 3d and 7d with chronological, untouched holdout periods. Include partial convergence, adverse divergence, fees, funding, executable VWAP, liquidity and capital/legging constraints. No strategy entry authorization until a forecast has passed the repository's existing out-of-sample validation gate.

### Explicit implementation boundary

The original full-universe screening collector remains snapshot-only (books15 on Bitget and sub.depth.full on MEXC). A separate scheduled incremental service now creates paired observations and persists raw events/checkpoints. Its full-universe acceptance gate is strict: all common symbols must have fresh valid books on both venues at run completion, and any terminal shard errors fail the run. The first successful run and subsequent multi-day reliability evidence are still required.


## Incremental capture deployment architecture — 2026-12-01

The scheduled incremental service uses 40-symbol shards on both exchanges. This is below Bitget's official recommendation of fewer than 50 channel subscriptions per connection. The MEXC shard size is a conservative implementation choice, not a claimed exchange hard limit. See the Bitget UTA Quick Start (https://www.bitget.com/docs/uta/quick-start) and MEXC futures contract API (https://mexcdevelop.github.io/apidocs/contract_v1_en/).

Each run:
1. Rebuilds the complete public Bitget/MEXC contract intersection.
2. Opens one Bitget UTA v3 and one MEXC incremental-depth socket per shard.
3. Acquires Bitget native WebSocket snapshots and MEXC REST snapshots while buffering incoming MEXC deltas.
4. Applies only contiguous Bitget seq/pseq and MEXC version updates.
5. Uses MEXC public depth commits only when they provide the exact missing version chain.
6. Invalidates and reconnects a whole shard on an unattributed integrity failure or socket disconnect.
7. Emits one-minute paired screening observations only when both books are fresh and timestamp-compatible; failed rows are retained with reasons.
8. Writes compressed raw events, paired observations, book checkpoints with SHA-256 manifests, health heartbeat and per-symbol status.
9. Uploads all evidence as a GitHub Actions artifact retained for 90 days.

A checkpoint is never used as a restart continuity anchor. Each scheduled run starts from fresh exchange snapshots. The schedule runs every 15 minutes with a 10-minute capture; GitHub Actions is periodic infrastructure, not an always-on daemon. Full 511-contract live acceptance and multi-day reliability are not yet claimed.


## Full-universe incremental deployment failures and fixes — 2026-12-01

The first full live capture attempt (run 46532623301) demonstrated that Bitget UTA v3 scales across the 511-symbol intersection: 511/511 snapshots, 2,690,903 updates, 13 connections, zero reconnects and zero integrity failures. MEXC, however, returned 510 errors on 285 REST snapshots, recorded zero pongs and repeatedly closed/reconnected channels after the client failed to keep the heartbeat active during the long snapshot initialization. The run did not pass.

A second run (46534096642) with independent heartbeats recorded 98 MEXC pongs and 500,931 updates, but still returned 75 REST code-510 responses and encountered a delayed MEXC update whose version was lower than the version already included in the REST snapshot. That run also failed the full-universe gate.

The implementation was revised accordingly:
- MEXC heartbeats run independently of snapshot fetching and data traffic; the server's documented ping interval is 10–20 seconds and the service sends every 15 seconds.
- REST depth and depth_commits calls share a serialized 300ms request interval. The official MEXC documentation lists a rate limit of 20 requests per 2 seconds for both endpoints. Code-510 responses receive bounded retries.
- Snapshot synchronization now discards every event at or below the REST snapshot version, even if it is received after the REST response due to network buffering. Only versions newer than the snapshot are replayed, and they must be exactly contiguous.
- An unattributed idle-channel timeout notice is logged without automatically destroying every book in the shard; freshness and subsequent version continuity remain mandatory.

Official MEXC references:
- Depth endpoint and rate limit: https://mexcdevelop.github.io/apidocs/contract_v1_en/#get-the-contracts-depth-information
- Depth-commit endpoint and rate limit: https://mexcdevelop.github.io/apidocs/contract_v1_en/#get-a-snapshot-of-the-latest-n-depth-information-of-the-contract
- WebSocket ping/pong and one-minute timeout: https://mexcdevelop.github.io/apidocs/contract_v1_en/#detailed-data-interaction-commands
- Incremental depth synchronization and exact version continuity: https://mexcdevelop.github.io/apidocs/contract_v1_en/#how-is-depth-information-maintained

The latest six-minute full-universe validation run is the next acceptance attempt. No production pass is claimed until it demonstrates all 511 books valid and fresh on both venues and at least one quality-passing paired observation for every common contract.


A third full-universe attempt (run 46535105142) eliminated the REST 510 failures and initialized all 511 MEXC books, with 112 pongs. It nevertheless encountered 13 simultaneous abrupt MEXC socket closures and one pong timeout; only 162 books remained valid at completion. Bitget again maintained all 511 books without reconnects. The next correction globally serializes MEXC subscription sends at 10 requests/second across the 13 shards, avoiding the earlier aggregate burst of hundreds of subscription messages per second. This pacing is a conservative implementation guard; the cited official futures documentation does not publish a definitive per-connection subscription cap.


## MEXC incremental reader backpressure correction — 2026-12-01

The third full-universe attempt (run 46535105142) showed 511/511 MEXC snapshots but only 162 valid books at completion, with 14 reconnects across 13 shards and 112 pongs. It also wrote a 108 MB compressed raw event journal in six minutes. The exact remote close cause was not returned by the exchange.

A code-level backpressure path was found: the reader awaited insertion into a bounded queue while the shard fetched all 40 REST snapshots sequentially; the consumer did not drain the queue until the complete snapshot loop ended. A blocked queue write could therefore stop the reader from receiving heartbeat responses. This is a plausible explanation consistent with the observed disconnect pattern, not a proven exchange-side diagnosis.

The MEXC pipeline now:
1. Sends a subscription for one symbol, fetches its REST snapshot, and immediately reconciles buffered updates against the snapshot version before proceeding to the next symbol.
2. Drains updates for already initialized symbols after every REST snapshot, rather than waiting for all symbols in the shard to initialize.
3. Buffers only pre-snapshot updates for symbols whose snapshot has not yet been accepted.
4. Uses non-blocking queue insertion and fails explicitly if the bounded queue overflows.
5. Records per-shard maximum queue depth and pending-frame high-water marks for diagnosis.

The source and test workflows pass (116 tests on the latest main revision). The revised live run is still the acceptance test; full-universe operational status remains pending until artifact evidence verifies all 511 books on both venues and quality-passing paired observations for all 511 contracts.

Bitget protocol note: the current UTA v3 JSON depth channel uses seq/pseq continuity. Bitget's May 19, 2026 change log says the checksum field was removed from UTA depth channels and directs clients to use seq and pseq for consistency verification. Do not apply the legacy Classic v2 CRC32 checksum rules to the UTA v3 feed.


The per-symbol MEXC snapshot loop also uses a bounded drain operation (maximum 2,000 queued frames per invocation). This prevents continuous market updates from keeping a drain-until-empty loop alive indefinitely and starving subsequent REST snapshots. The reader queue uses non-blocking writes; a full queue is a recorded terminal condition rather than a silent reader stall.


## MEXC continuous queue-consumer architecture — 2026-12-01

The sixth live attempt (run 46538269689) showed that a bounded 2,000-frame drain was insufficient: all 13 MEXC shards still reached the 100,000-frame queue cap. MEXC had 464 snapshots, 756,954 applied updates and 228 pongs, but only 55 books remained valid at completion. The explicit queue-overflow failure correctly prevented an operational pass.

The current implementation replaces snapshot-loop draining with a dedicated consumer task per shard. The consumer processes WebSocket frames and snapshot-ready/snapshot-failed markers from one FIFO queue. It continuously updates initialized books while the main coroutine obtains REST snapshots for remaining symbols. Only pre-snapshot frames for symbols awaiting their first snapshot are buffered. Control markers are enqueued with a consumer-health check; reader frame insertion remains non-blocking and fails closed on queue overflow.

The revised live capture run must demonstrate that queue depth remains bounded, all 511 MEXC snapshots initialize, all 511 books remain valid at completion, and paired quality coverage spans all 511 common contracts. The current commit's tests pass (116); deployment acceptance is pending.


## MEXC snapshot throughput and journal-volume improvements — 2026-12-01

The seventh live attempt (run 46539519221) validated the continuous consumer: MEXC queue high-water marks stayed below 1,800 frames per shard, with no queue overflows. It still initialized only 223 snapshots in the 6-minute push window because each shard waited for a REST response before subscribing its next symbol; one shard also experienced a remote close without a close frame. Bitget remained stable at 511/511 snapshots and zero reconnects.

The next implementation improves snapshot throughput without removing the global rate ceiling. PublicRestClient now serializes only request-start scheduling under a thread lock, allowing network requests to overlap. MEXC uses an eight-request semaphore and a 0.11-second request-start interval (about 9.1 requests/second), below the documented 20 requests per two seconds for the depth endpoint. WebSocket subscriptions are paced at 0.05 seconds. Push-triggered full-universe validation is extended to 600 seconds.

Routine raw WebSocket frames are no longer persisted by default. The production evidence set consists of protocol/control events, one-minute paired observations, per-minute hashed checkpoints, run metadata and per-symbol status. Full wire-frame journaling remains available with the explicit --record-raw-frames diagnostic option. This avoids creating roughly 95 MB of compressed raw wire logs per short run by default.

The current live validation is run 46540741789 on commit b0ee0a4. Tests pass (117). The run must demonstrate all 511 MEXC snapshots, no terminal shard errors, 511 valid books at completion, and quality-passing paired coverage across all 511 contracts before acceptance.


## Order-book hot-path and MEXC rate-limit optimization — 2026-12-01

The eighth live attempt (run 46540741789) maintained Bitget 511/511 with 2.43 million updates and no reconnects. MEXC initialized 238 snapshots, ended with 186 valid books, applied 3.34 million updates, and encountered 64 code-510 REST rate-limit retries, six snapshot failures and six reconnects. Fourteen depth-commit recoveries applied 398 commits, but one gap could not be bridged because the returned 1,000-commit window no longer contained the required versions. The collector correctly invalidated that shard rather than publishing an uncertain book.

The main CPU hot path was also identified: the order-book state machine sorted both full sides and recomputed max/min after every delta. It now caches best bid/ask, updates them incrementally, and trims only when a side exceeds the configured level cap. This reduces repeated work on the millions of incremental frames observed during a 10-minute run.

MEXC REST request-start pacing is reduced to 0.25 seconds (4 requests/second) while retaining up to eight in-flight requests. Full raw WebSocket journaling is now correctly opt-in on both venues; production artifacts retain protocol/control events, one-minute paired observations, hashed book checkpoints and per-symbol status without the 100 MB raw frame log.

The new source/test state has 121 passing tests. Live full-universe validation remains pending; the next run must confirm that lower CPU cost and lower REST request pressure prevent consumer lag, 510 responses and unrecoverable version gaps.


## MEXC symbol-local resnapshot recovery — 2026-12-01

The earlier 10-minute run 46540741789 exposed one important failure mode: an incomplete `depth_commits` response raised through the consumer and caused every book in that 40-symbol shard to be invalidated, even though only one symbol had an unreconciled version gap.

Commit `7e1064d` changes the behavior:
- On a gap, stale/reordered update, or invalid book, reacquire a full REST depth snapshot for that symbol.
- Replace that symbol's local book from the new snapshot.
- If the triggering update is newer than the snapshot, apply a complete contiguous `depth_commits` bridge when available.
- If the bridge is not complete, retry with a second fresh snapshot.
- If bounded recovery still fails, quarantine only that symbol, record the reason, suppress further updates during a 30-second cooldown, and continue the other symbols on the shard.

The tests cover snapshot-covered events, contiguous update after a fresh snapshot, exact depth-commit bridge, retry after a missing commit version, and per-symbol quarantine after recovery exhaustion. GitHub Actions test run [46543970727](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46543970727) passed with 123 tests.

The full-universe validation run [46543970876](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46543970876) is currently running on the recovery change. It must still prove that 511/511 books are fresh on both venues and that all common symbols achieve paired screening-quality coverage. The service is not yet accepted as operational.


## MEXC shard reconnect grace and revised capture acceptance — 2026-12-01

The ninth attempt, run 46543970876, reached all 511 Bitget books and 510 unique MEXC snapshots. The MEXC symbol-local recovery code recovered all 10 version-gap incidents successfully. It did not, however, recover the full universe after three remote MEXC connections closed without a close frame. Those three shard reconnects left 89 MEXC books invalid at the end of the 10-minute capture window; a further symbol had not yet received its initial snapshot. The service failed closed as intended.

The next correction changes the run lifecycle rather than relaxing the book integrity checks:
- Keep the observation window at 600 seconds.
- Keep all WebSocket shards active for a bounded additional 120 seconds after observations stop.
- Let reconnecting shards finish fresh snapshot initialization during this grace period.
- Write a final 511-row paired acceptance sample after recovery grace, with final per-symbol quality reasons.
- Require complete source snapshots, valid books at run completion, every common symbol to have at least one quality-passing paired observation during the run, and no terminal shard failures.
- Continue to report end-of-run freshness counts and final pair-quality failures. The 120-second book-age and 60-second corrected source-skew gates remain unchanged for each paired observation. A book with no new delta can remain sequence-valid when the stream is healthy; it is not misrepresented as a fresh paired observation.

The explicit gate is implemented as a separately tested helper, and workflow manual-run timeout allows the recovery grace. A new live full-universe run is required before the pipeline can be accepted.
