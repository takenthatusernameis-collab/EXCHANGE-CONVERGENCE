# EXCHANGE-CONVERGENCE

Research and paper-simulation framework for a single-position Bitget–MEXC convergence strategy across the complete common universe of USDT-quoted, USDT-settled linear perpetual contracts.

**Safety boundary:** unauthenticated public market data only. No private endpoints, real orders, deposits, withdrawals or management of other bots.

## Current status

**Stage: public market-data collection foundation.**

The project has read-only REST adapters, a complete current common-universe audit, paired ticker capture, and a continuous paired multi-level depth snapshot collector. A live 64.7-second smoke run subscribed to five common contracts on both venues and produced 2,939 paired observations, of which 2,801 (95.3%) passed the configured timestamp-quality gates. This is a connectivity and data-quality smoke test—not a strategy, backtest or paper portfolio.

See STATUS.md, docs/STRATEGY_SPEC.md and docs/RESEARCH_FINDINGS.md.

## Strategy invariants

- Start from **all** USDT-quoted, USDT-settled, linear perpetual contracts listed on both Bitget and MEXC.
- Construct and preserve the complete common universe before applying liquidity, spread-data-quality or order-book-depth filters.
- Keep unmatched, ambiguous and ineligible instruments auditable with explicit reasons.
- Maintain at most one active underlying spread: short the rich venue and long the cheap venue.
- Equal USDT notional on both legs; 2x leverage per leg; no averaging or pyramiding.
- Select and rotate by expected net value after all frictions.
- Reconcile exchange balances after closure and model capital movements explicitly.
- Keep the research and independent paper ledger auditable and restart-safe.

## Signal and execution interpretation

The signal spread is:

    S = 100 * ln(Bitget_mid / MEXC_mid)

It is not a fill price. If Bitget is richer, entry sells Bitget at its bid and buys MEXC at its ask; reverse the venues if MEXC is richer. PnL must be computed from each leg's executable VWAP, normalized base quantity and actual entry/exit direction.

Bitget USDT-M order quantities and its depth quantities are base units. MEXC order-book quantity fields are contract counts; multiply by each contract's contractSize before comparing depth, sizing or constructing normalized OrderBook objects.

Each venue receives at most half of total equity as initial margin allocation. At 2x per leg, each leg's notional is at most total portfolio equity, so pair gross notional is at most 2x total equity.

## Run the public-data workflows

~~~bash
python -m pip install -e ".[dev]"
python -m exchange_convergence.audit --output-dir audit-output --depth-sample-size 50
python -m exchange_convergence.stream_capture --output-dir bbo-output --duration-seconds 300 --max-symbols 10
python -m exchange_convergence.depth_capture --output-dir depth-output --duration-seconds 300 --max-symbols 5
pytest
~~~

The BBO and depth collectors are also available as manually configurable GitHub Actions workflows. The depth workflow uses Bitget Classic v2 `books15` snapshots and MEXC `sub.depth.full` snapshots at 20 levels. It stores raw WebSocket frames, parsed depth snapshots and paired observations as workflow artifacts. No private API credentials are required.

The audit calls aggregate public contract and ticker endpoints for both exchanges. It writes:

- common_universe.csv: every unique currently returned common USDT linear perpetual, regardless of paused/delivering/API-trading status.
- unmatched_and_quarantined.csv: unmatched listings and ambiguous canonical identities.
- market_snapshot.csv: paired ticker prices, turnover, timestamp skew, signed log-mid spread and gross executable top-of-book entry edge for every common contract with both tickers.
- paired_depth.jsonl.gz: paired normalized REST depth snapshots for a configurable diagnostic sample, ranked by the weaker venue's 24-hour turnover.
- parsed_market_inputs.json.gz and summary.json: parsed inputs, counts, data-quality metrics and failures.

**The depth sample is not the eligible trading universe.** Unsampled instruments remain in common_universe.csv; no liquidity or target-size depth threshold is being presumed. The initial workflow uploads the audit as a GitHub Actions artifact for 30 days.

## Important data limitations

The live depth collector now captures forward full-depth snapshots from both exchanges, but it does not yet reconstruct a persistent incremental book or enforce cross-message sequence continuity/recovery. The smoke run covered only five selected contracts for about one minute; the other common-universe contracts were not streamed. MEXC's public API provides full-depth and incremental WebSocket channels, but a long-duration historical MEXC order-book archive comparable to Bitget's downloadable futures depth has not been verified. Persistent long-running capture, complete-universe coverage, sequence/version integrity, reconnect recovery and capture-gap monitoring remain prerequisites for execution-realism claims.

Current endpoint behavior, schema and unit assumptions are recorded in docs/RESEARCH_FINDINGS.md. The audit is a point-in-time current listing, not a historical-universe reconstruction.

## Project layout

~~~text
.
├── .github/workflows/
│   ├── tests.yml
│   ├── universe-audit.yml
│   ├── bbo-stream-capture.yml
│   └── depth-stream-capture.yml
├── config/research.yaml
├── docs/
│   ├── RESEARCH_FINDINGS.md
│   └── STRATEGY_SPEC.md
├── src/exchange_convergence/
│   ├── adapters.py
│   ├── audit.py
│   ├── costs.py
│   ├── depth_capture.py
│   ├── execution.py
│   ├── stream_capture.py
│   ├── models.py
│   ├── signals.py
│   └── universe.py
├── tests/
│   ├── test_adapters.py
│   └── test_core.py
├── pyproject.toml
└── STATUS.md
~~~

## Non-goals

- No live trading or private trading API integration.
- No real transfer or withdrawal code.
- No claim of profitability before robust out-of-sample and forward-paper evidence.
- No use of other repositories' strategy logic; only general operational lessons may be reused.
