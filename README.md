# Exchange Convergence

A unified, public-data-only Bitget–MEXC cross-venue convergence **paper simulation**. The system compares the same USDT-margined perpetual contract on both venues, sells the relatively rich venue and buys the relatively cheap venue, and only simulates a paired position when the independent forecast, executable-book, fee/slippage, signed funding, measured execution-delay, portfolio and accounting checks pass.

**No real orders, private API endpoints, testnet orders, deposits or withdrawals are used.**

## Current operating model

There is one recurring foreground operating cycle: the **🚦 LIVE PAPER SIMULATION — ACTION RUNNER**, scheduled every 15 minutes, with manual dispatch available. It captures the common universe, market data and depth; refreshes historical basis evidence; evaluates the forecast; estimates candidate-specific costs; simulates portfolio decisions and paired fills when authorized; updates the persistent paper ledger; and publishes an auditable run bundle.

Source-code pushes run CI but do not start a long capture cycle. Auxiliary research and diagnostic workflows are manual-only and do not create a second recurring strategy runner. The foreground cycle owns observation, research, decision, execution simulation, risk management and accounting.

A `NO_TRADE` result is a valid operating outcome. The system must not weaken a gate, replace missing fee/depth evidence with zero, or create a position merely to demonstrate activity.

## Strategy contract

- Universe: common Bitget and MEXC USDT-margined linear perpetuals.
- Contract eligibility: matching underlying, API-tradable status, current liquidity, synchronized market data, valid depth and acceptable price-scale consistency.
- Candidate direction: short the rich venue and long the cheap venue.
- Portfolio: one best paired opportunity at a time; equal-notional legs; no averaging, pyramiding or overlapping positions.
- Paper sizing: 100 USDT total simulated capital, split 50 USDT per venue; 2× leverage per leg; target 100 USDT notional per leg (up to 200 USDT combined gross notional), subject to contract minimums, precision, executable depth and available paper balance. The legacy 10 USDT no-trade account is migrated by recording a one-time 90 USDT virtual capital contribution; it is not trading P&L.
- Leverage assumption: 2× per leg. This is a simulation parameter, not a request to change any exchange account.
- Switching: a new candidate must clear the remaining value of the current position plus observable exit/entry fees and book-walk execution impact, and the configured hurdle.
- Exits: tested convergence, economic remaining-value, holding-horizon and risk rules. A failed or partial leg is handled through the paired-execution and emergency-unwind state machine.
- Primary stop-loss: exit when cumulative **net pair P&L** reaches a loss of **20% of combined deployed margin** (each executed leg notional divided by configured leverage). Net pair P&L includes both legs' executable mark-to-market, entry and exit fees, the one-time modeled entry-delay cost, additional costs and realized funding receipts/payments. Slippage is already reflected in executed fill prices and is not deducted twice. Venue-level P&L is reconciled to pair P&L within a strict 1e-18 USDT Decimal-rounding tolerance. The tiny residual is reported separately and is not used to alter either leg's independently calculated P&L; larger mismatches fail closed.
- Separate venue emergency protection: exit if either leg's own net P&L reaches a loss of **50% of that leg's entry margin**. This remains because the exchanges do not share collateral; it is an independent catastrophic safeguard, not the primary strategy stop or an exchange-calculated liquidation price.

## Unified cycle

```mermaid
flowchart TD
    A[Common USDT perpetual universe] --> B[Public REST and WebSocket capture]
    B --> C[Paired depth and data-quality screening]
    C --> D[Matched 180-day daily-basis history]
    D --> E[Chronological walk-forward forecast]
    C --> F[Fresh executable-book cost model]
    E --> G[Candidate net-value and risk gates]
    F --> G
    H[Funding history and current rates] --> G
    G --> I[ENTER / HOLD / EXIT / SWITCH / NO_TRADE]
    I --> J[Paired paper fills and failure recovery]
    J --> K[Persistent ledger, equity and drawdown]
    K --> L[Auditable run bundle and next cycle]
```

### Forecast evidence

The 24-hour convergence forecast uses matched, completed UTC daily candle closes from both venues as a historical *basis proxy*. The live candidate feature is calculated from current quality-passed paired market observations and compared with that historical distribution.

The validation is chronological and block-based. It requires, at minimum:

- 30 independent training time blocks and 15 independent holdout blocks;
- at least 20 distinct training assets and 10 distinct holdout assets;
- per-stratum event, asset and block coverage;
- calibration error within the configured maximum and Brier performance better than the baseline.

A candidate forecast is not authorized merely because its spread is large or its historical descriptive frequency looks attractive. A failed, incomplete or stale validation remains non-authorizing.

### Execution and accounting


### Measured profitability cost budget

The entry profitability gate accounts for:

- Entry and exit taker fees, calculated from each venue's published contract fee metadata and modeled fill notionals.
- Entry and immediate round-trip exit slippage, calculated by walking captured order-book depth and comparing each fill VWAP with that venue's midpoint. This is exact for the captured snapshot, not a guarantee of a future exit book.
- Execution-delay cost, estimated from the 95th percentile of observed absolute spread changes and both venues' absolute price returns over adjacent 30–90 second observations. At least 30 valid synchronized observations are required. This is a market-movement estimate, not an exchange fee.
- Signed funding cash flow for the next scheduled settlement when the captured exchange rate and timestamp metadata establish that the current published rate applies. Positive funding receipts reduce net costs; negative funding payments increase them. The rich leg is short and the cheap leg is long, so the sign depends on both venue rates and direction. Later settlements without a currently applicable published rate are shown as unpriced rather than extrapolated as losses or income.

The profitability equation is **fees + slippage + execution-delay estimate − signed funding cash flow**. Actual settled funding is reconciled into realized paper P&L at exit.

Capital-lockup APR, P99 legging-risk, stress-scenario emergency-unwind and model-uncertainty reserves remain excluded from expected expenses. Sequential-entry and emergency-unwind simulations remain operational pass/fail safeguards, but hypothetical losses are not charged as expected costs.

The execution model walks current venue-specific depth, applies the effective taker-fee schedule, calculates entry/exit slippage from modeled fill VWAPs versus venue midpoints, estimates a measured execution-delay charge from synchronized observations, and includes signed funding for the next currently priced settlement. It checks venue-specific margin exposure. Sequential-entry and emergency-unwind replays remain hard execution-safety checks; their scenario losses are not added as expected expenses. Settled funding is reconciled into realized paper P&L when a position exits. The model simulates partial fills, failure handling, exits and switching. Paper-ledger writes are idempotent and persisted across workflow runs. Every completed cycle also appends a timestamped mark-to-market point to `paper-state/equity_curve.jsonl` and regenerates `equity_curve.csv` plus `equity_curve.svg`. The curve includes realized and unrealized P&L, peak equity, drawdown and mark-quality status; unavailable marks remain explicit gaps rather than being forward-filled. Legacy flat history is reconstructed only where the historical ledgers prove that no positions were opened or closed.


The latest generated curve is also published to the repository's default `main` branch after the durable paper-state commit, so it is visible directly from the repository overview rather than requiring users to switch branches. The `paper-state` branch remains the canonical append-only ledger; the root-level SVG and CSV are presentation mirrors.

### Live paper equity curve

The **human-readable report** is the recommended starting point: it summarizes starting capital, latest equity, net P&L, return, maximum drawdown, cycle count and the latest paper decision. It explicitly explains when a flat line means no trades have occurred.

- [Read the latest human-readable equity report](equity_curve.md)

![Continuously updated live paper equity curve](equity_curve.svg)

- [Open the equity chart (SVG)](equity_curve.svg)
- [Download the cycle-by-cycle equity data (CSV)](equity_curve.csv)
- [Inspect the canonical append-only JSONL history](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/blob/paper-state/equity_curve.jsonl)

The full per-run capture is archived separately. The persistent live feature cache is compacted to the latest quality-passed observation per asset per UTC hour for 16 days; a separate one-minute execution-risk tape is retained for eight hours. The long-horizon forecast history is stored separately in the 180-day daily-basis ledger.

## MEXC API compatibility

The MEXC integration uses the current Futures REST host and the Protobuf WebSocket protocol:

- REST: `https://api.mexc.com`
- WebSocket: `wss://contract.mexc.com/edge?Trans-Protocol=Protobuf`
- Protobuf wrapper fields decoded: `ContractWrapper.depthInfo`, `depthMerge` and `tickerDetail`; both depth payload variants are accepted, with range-aware sequencing when begin/end versions are present.
- Raw binary frames are retained as Base64 in audit records.
- Effective API fee floors: 0.06% maker and 0.08% taker, based on the published API-only Futures fee schedule. Contract metadata can increase these floors; it cannot reduce them.

See [MEXC API compatibility and fee policy](docs/MEXC_API_COMPATIBILITY.md).

## Important limitations

- Historical daily closes are a basis proxy, not historical bid/ask or order-book replay. Historical forecast validation does not claim to reconstruct historical executable fills.
- Execution costs and fills are evaluated against current captured depth. Missing depth, fee, funding, freshness, venue-balance or risk inputs block authorization rather than being imputed as zero.
- Venue capital is pre-funded in the paper model. No real transfer or rebalancing is performed.
- The system is research software. A validated paper result is not proof of future profitability and does not authorize live trading.

## GitHub Actions

- `.github/workflows/incremental-universe-capture.yml`: the single 15-minute foreground operating cycle, plus manual dispatch.
- `.github/workflows/tests.yml`: lint and automated tests on repository changes.
- Other research/diagnostic workflows are manual-only and do not form a second recurring strategy tier.

The completion sequence and hard acceptance criteria are in [docs/COMPLETION_PLAN.md](docs/COMPLETION_PLAN.md). The current state, latest evidence and outstanding fail-closed gates are recorded in [STATUS.md](STATUS.md). Workflow runs and release bundles are the source of operational truth.

## Development and local tests

```bash
python -m pip install -e ".[dev]"
ruff check .
pytest
```

All strategy execution in this repository is paper-only.
