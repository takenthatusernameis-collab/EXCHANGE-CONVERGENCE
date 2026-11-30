# Initial API and data-feasibility findings

**Research checked:** 2026-11-30. These findings are a starting point, not a substitute for live endpoint smoke tests and response-schema validation.

## Bitget

- USDT-M contract metadata: GET /api/v2/mix/market/contracts?productType=USDT-FUTURES. The documented response includes baseCoin, quoteCoin, supported margin coins, minTradeNum, sizeMultiplier, symbolType, minTradeUSDT, symbolStatus, fundInterval, leverage limits and fee fields. The project must verify symbolType=perpetual, USDT quote/margin support and a tradable status; never infer eligibility from symbol suffix alone.
- Ticker: GET /api/v2/mix/market/ticker exposes bid, ask, sizes, timestamp, 24-hour volume and USDT volume fields.
- Merged depth: GET /api/v2/mix/market/merge-depth provides bid/ask price and quantity levels and a matching-engine timestamp.
- Candles: v3 history-candles supports USDT futures and 1m/3m/5m/15m/30m/1H/4H/6H/12H/1D intervals. The documented query range is limited to 90 days per request.
- Funding: v3 current-fund-rate exposes the funding interval and next update; v3 history-fund-rate exposes settlement records for the last 90 days.
- Bitget's Data Download Center documents historical futures candles, public trades and depth downloads beyond API query windows, in many cases back to 2018. Availability, format and practical retrieval must be verified before depending on it for automated backtests.

## MEXC

- Contract details: GET /api/v1/contract/detail (legacy public docs) / the newer contract-info documentation expose baseCoin, quoteCoin, settleCoin, futureType, contractSize, priceUnit, volUnit, minVol, maxVol, state, fee rates and API availability. The current docs also describe fee modes and tiered schedules; adapter code must preserve the returned metadata rather than hard-code one fee rate.
- Ticker: GET /api/v1/contract/ticker exposes best bid/ask, last price, 24-hour volume/turnover, open interest, funding rate and timestamp.
- Depth: GET /api/v1/contract/depth/{symbol} exposes current bids/asks, timestamp and version. The legacy docs recommend WebSocket for live market trends and depth.
- Candles: GET /api/v1/contract/kline/{symbol} supports Min1 through Month1 intervals and returns up to 2,000 observations per request; longer ranges require pagination by time window.
- Funding: current funding and historical funding-rate endpoints are documented, with settlement timestamps and collection cycles.
- The reviewed public documentation does not establish a long-history MEXC order-book archive comparable to Bitget's download center. The project must not claim historical MEXC depth is available until an actual source is independently verified. Capture synchronized live books prospectively.

## Critical research constraint

A historical backtest built from candles or trades can test signal behavior and rough spread persistence, but cannot establish realized executable fills, historical market impact, or the true depth available on both venues. Until a paired Bitget/MEXC order-book dataset has accumulated, all execution results must be labeled as modeled scenarios, not validated historical fills.

## Implementation consequences

1. Keep the complete common universe separate from the eligible universe.
2. Normalize venue-native contract quantities to base-asset quantities before comparing depth or sizing legs. MEXC's contractSize must be applied to contract counts; Bitget's USDT-M order quantity is documented in base currency.
3. Keep each venue's own symbol, tick, quantity step, minimum notional, fee and funding schedule.
4. Store exchange timestamp and local receive timestamp for every snapshot; use synchronized cross-venue observations.
5. Prefer WebSockets for continuous books, with REST snapshots for initial state and recovery.
6. Do not start a forward paper-performance claim until data continuity and capture uptime have been measured.

## Official sources

- Bitget contract metadata and market endpoints: https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market
- Bitget market data and historical candles: https://www.bitget.com/docs/catalog/market/market-data
- Bitget funding endpoints: https://www.bitget.com/docs/catalog/market/derivatives
- Bitget data download center: https://www.bitget.com/legacy-docs/uta/data-download-center
- MEXC contract API documentation: https://mexcdevelop.github.io/apidocs/contract_v1_en/
- MEXC current contract info: https://www.mexc.io/api-docs/futures/market-endpoints/get-contract-info
- MEXC ticker: https://www.mexc.io/api-docs/futures/market-endpoints/get-ticker-contract-market-data
- MEXC funding history: https://www.mexc.io/api-docs/futures/market-endpoints/get-funding-rate-history
