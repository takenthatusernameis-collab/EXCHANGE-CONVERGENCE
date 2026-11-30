# EXCHANGE-CONVERGENCE

Research and paper-simulation framework for a single-position Bitget–MEXC cross-exchange convergence strategy on the complete common universe of USDT-margined linear perpetual contracts.

**Safety boundary:** public market data only. No private endpoints, real orders, deposits, withdrawals or management of other bots.

## Current status

**Stage: Foundation.**

The repository was initially empty. Version 0.1 establishes the first domain models, canonical universe matching, basic spread calculations, book-walk fills, fee/funding arithmetic and regression tests. It does **not** yet contain exchange ingestion, a historical backtester, a forward data collector or a live paper portfolio.

See STATUS.md, docs/STRATEGY_SPEC.md and docs/RESEARCH_FINDINGS.md.

## Strategy invariants

- Start from **all** USDT-quoted, USDT-settled, linear perpetual contracts listed on both Bitget and MEXC.
- Construct the complete common universe before applying liquidity, spread-data-quality or order-book-depth filters.
- Retain all excluded contracts and explicit exclusion reasons.
- Maintain at most one active underlying spread: short the rich venue and long the cheap venue.
- Equal USDT notional on both legs; 2x leverage per leg; no averaging or pyramiding.
- Select and rotate by expected net value after all frictions.
- Rebalance exchange capital after closure using explicit simulated transfer states and costs.
- Keep research/backtests and the independent forward paper ledger auditable and restart-safe.

## Important interpretation

The signal spread is 100 × ln(Bitget_mid / MEXC_mid). It is not a fill price. A Bitget-rich entry sells at the Bitget bid and buys at the MEXC ask; the reverse applies when MEXC is rich. PnL is computed from each leg's executable VWAP, normalized base quantity and actual entry/exit direction. Fee and funding cash flows are explicit ledger items.

Each venue receives at most half of total equity as initial margin allocation. At 2x per leg, the notional of each leg is at most total portfolio equity, so pair gross notional is at most 2x total equity—not 2x the entire portfolio on each venue in addition to the other leg.

## Feasibility constraint

Bitget documents a futures data-download center for historical candles, public trades and depth. The MEXC public docs reviewed here document live depth, historical candles and funding history, but do not establish a matching long-run historical depth archive. Early candle-driven tests can assess signal behavior but must not be described as fully realistic historical execution validation. Forward synchronized order-book capture is required.

## Project layout

~~~text
.
├── .github/workflows/tests.yml
├── config/research.yaml
├── docs/
│   ├── RESEARCH_FINDINGS.md
│   └── STRATEGY_SPEC.md
├── src/exchange_convergence/
│   ├── costs.py
│   ├── execution.py
│   ├── models.py
│   ├── signals.py
│   └── universe.py
├── tests/test_core.py
├── pyproject.toml
└── STATUS.md
~~~

## Local setup

~~~bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
~~~

## Planned development sequence

1. **API adapters and schema validation:** public contract metadata, ticker, order-book, candle and funding endpoints; timestamp and unit normalization; retry/rate-limit discipline.
2. **Universe audit:** full common-universe exports, duplicate mapping quarantine, contract-size/precision compatibility and exclusion reasons.
3. **Paired market-data capture:** WebSocket-first order-book capture, REST snapshot recovery, timestamp diagnostics, append-only raw data and coverage monitoring.
4. **Signal research:** absolute log spread, asset-specific Z-score and empirical percentile; chronological event studies and convergence calibration.
5. **Execution and accounting:** two-leg order-book walks, asynchronous-leg risk, funding settlement, fees, partial fills, capital balances and transfer state machine.
6. **Historical signal backtest:** strictly distinguish measured historical inputs from modeled fill assumptions; preserve a locked holdout.
7. **Independent paper simulator:** single position, switching economics, risk exits, persistent ledgers and restart recovery.
8. **Operational reporting:** universe coverage, opportunity ranking, trade ledger, costs, equity, drawdown and failure diagnostics.

## Non-goals

- No live trading or private trading API integration.
- No real transfer or withdrawal code.
- No claim of profitability before robust out-of-sample and forward-paper evidence.
- No use of other repositories' strategy logic; only general operational lessons may be reused.
