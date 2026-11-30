# API and data-feasibility findings

**Research checked:** 2026-11-30. These findings are based on current public exchange documentation and should be rechecked whenever adapters are changed. API response fixtures are tested locally; live response validation is performed by the public-universe audit workflow.

## Bitget

- **Contract metadata:** GET /api/v2/mix/market/contracts?productType=USDT-FUTURES. The response contains baseCoin, quoteCoin, supportMarginCoins, minTradeNum, sizeMultiplier, priceEndStep, pricePlace, symbolType, minTradeUSDT, symbolStatus, makerFeeRate and takerFeeRate. The parser accepts only USDT-quoted/margined linear perpetuals into the canonical common universe. Status is preserved rather than used to delete a contract from the membership record.
- **All tickers:** GET /api/v2/mix/market/tickers?productType=USDT-FUTURES. The parser uses bidPr, askPr, bidSz, askSz, quoteVolume and ts. quoteVolume is used as the venue's reported 24-hour quote turnover.
- **Merged depth:** GET /api/v2/mix/market/merge-depth with productType, symbol, precision=scale0 and a requested limit. The response contains price/quantity arrays and matching-engine timestamp ts. For USDT-M futures, depth quantities are base-asset quantities; they are not multiplied by a contract size.
- **REST market limits and history:** the official market API also documents futures candles and funding-rate endpoints. Historical query windows and endpoint limits differ; pagination and actual source coverage must be measured rather than assumed.
- **Historical depth:** the Bitget market-depth endpoint explicitly points to the Data Download Center for historical futures depth downloads. Availability, format, symbol coverage and retention must be independently tested before using it as a complete paired archive.
- **WebSocket depth:** Bitget documents the USDT-futures public books/books50 depth channels. A first snapshot is followed by incremental updates. The seq/pseq relationship is required for packet-loss detection; a broken sequence must invalidate the local book and trigger snapshot recovery.

## MEXC

- **Contract metadata:** GET /api/v1/contract/detail. Relevant fields include baseCoin, quoteCoin, settleCoin, futureType (1 perpetual, 2 daily in the documented schema), contractSize, priceUnit, volUnit, minVol, state, apiAllowed, and maker/taker fees. USDT quote plus USDT settlement is treated as linear; the public schema does not expose a separate inverse flag. minNotionalUSDT is not supplied in the legacy contract-detail response, so the adapter leaves it unknown; a notional minimum can only be evaluated from minVol * contractSize * current executable price, not from a guessed fixed constant.
- **All tickers:** GET /api/v1/contract/ticker. bid1, ask1, lastPrice, amount24 and timestamp are used. amount24 is retained as the venue-reported 24-hour turnover for USDT-quoted pairs; the raw parsed inputs are retained for audit.
- **REST depth:** GET /api/v1/contract/depth/{symbol} returns bid/ask levels and a timestamp. Each level's second element is contract volume; convert to base units using contractSize before comparing to Bitget depth. The third array element is order count, not volume.
- **Bounded recent depth snapshots:** GET /api/v1/contract/depth_commits/{symbol}/{limit} returns a limited number of latest depth snapshots. This is useful for recovery and short recent inspection, but it does not establish a long-history archive comparable to Bitget's data download offering.
- **WebSocket depth:** the public endpoint is wss://contract.mexc.com/edge. Subscribe to sub.depth for incremental depth; messages carry a version. The documented recovery process uses a REST full depth snapshot and recent depth commits. New message versions must be continuous; on a gap, rebuild the book rather than applying updates to a potentially corrupted state.
- **API trading availability:** apiAllowed and contract state are retained as metadata. They are not used to remove a contract from the complete common-universe inventory. Whether a contract is currently tradable is a separate eligibility decision.

## Current adapter and audit behavior

- All contract and ticker endpoints are called at aggregate/universe scope; discovery does not depend on symbol suffixes or a preselected list.
- The complete common universe is retained separately from unmatched and ambiguous identity rows.
- The ticker audit computes 100 * ln(Bitget_mid / MEXC_mid), gross top-of-book executable entry edge, each venue's turnover and cross-venue timestamp skew.
- The paired depth diagnostic sample is selected by the weaker venue's 24-hour turnover. This is only a data diagnostic to test both book schemas and unit normalization. It is not a final liquidity filter, not a trading universe and does not remove any unsampled contract.
- No minimum turnover threshold or target-size depth threshold is hard-coded. Those values must be determined by later strategy-size and cost research.
- The first audit artifact is a point-in-time view of current API listings. It cannot reconstruct expired, delisted or renamed instruments that the current APIs no longer return.
- The current REST sample is not a continuous collector. Do not treat its snapshots as historical fill evidence or a performance backtest.

## Official sources

- Bitget Classic futures market endpoints: https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market
- Bitget order-book depth channel: https://www.bitget.com/legacy-docs/uta/websocket/public/Order-Book-Channel
- Bitget data download center: https://www.bitget.com/legacy-docs/uta/data-download-center
- MEXC Contract API, including REST, depth commits and WebSocket depth maintenance: https://mexcdevelop.github.io/apidocs/contract_v1_en/
- MEXC current contract info: https://www.mexc.io/api-docs/futures/market-endpoints/get-contract-info
- MEXC ticker: https://www.mexc.io/api-docs/futures/market-endpoints/get-ticker-contract-market-data
- MEXC order-book depth: https://www.mexc.io/api-docs/futures/market-endpoints/get-contract-order-book-depth
