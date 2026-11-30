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
- **Classic v2 WebSocket depth:** books15 is a 15-level snapshot channel. The collector uses Classic v2 subscription fields instType=USDT-FUTURES, channel=books15, instId=symbol. The collector shards symbols into 40-symbol connections. A future transition to the full books or books50 channel must implement snapshot/update sequence continuity and pseq recovery; the current collector stores repeated full snapshots and does not claim incremental reconstruction.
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
