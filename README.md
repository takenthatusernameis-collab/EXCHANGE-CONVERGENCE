# EXCHANGE-CONVERGENCE

Research and paper-simulation framework for a single-position Bitget–MEXC convergence strategy across the full shared universe of qualifying USDT-margined linear perpetual contracts.

**Safety boundary:** unauthenticated public market data only. No private endpoints, real orders, deposits, withdrawals or management of other bots.

## Paper-simulation authorization status

**Strategy-level paper simulation is not running and is not yet authorized.** The scheduled GitHub Actions workflow runs public market-data capture only; it is not a strategy runner. `PaperLedger` is a local library component with no exchange connectivity, and no workflow currently generates strategy entries or exits. The two accepted 511-contract capture runs establish short-window data-collection coverage, not a validated trading signal or executable paper performance.

A live shadow-observation stage now runs after each scheduled full-universe capture. It writes one auditable record per quality-passing paired observation and a diagnostic latest-spread ranking. This is deliberately not a strategy simulator: it emits no convergence probabilities, simulates no fills, authorizes no entries and opens no paper positions.\n\nDo not open or book paper positions until all of the following are independently complete and evidenced: (1) a convergence/event-study model trained and validated on strictly chronological, untouched holdout data with calibrated outcome probabilities; (2) empirical, target-notional liquidity and venue fee calibration; (3) executable paired-book entry/exit simulation including partial and sequential fills, legging exposure and emergency closure; (4) independent funding-event ingestion and reconciliation; (5) simulated cross-venue capital-transfer and unavailable-capital accounting; (6) historical/forward paper evaluation with net equity, drawdown and cost attribution; and (7) multi-day scheduled-capture reliability and gap monitoring. The existing fail-closed authorization gate must remain mandatory; missing evidence must block entries rather than be replaced with optimistic defaults.

## Universe construction: venue inventories first, intersection second

The system retrieves the contract inventory independently from each venue. It preserves the full returned Bitget USDT-FUTURES catalog and the broad MEXC contract catalog. MEXC's separate country-aware catalog is retained as an availability/configuration overlay rather than allowed to narrow universe membership. Non-qualifying products, paused/offline listings and API restrictions remain visible where reported.

It then identifies every USDT-quoted, USDT-settled linear perpetual on each venue. Only after both qualifying sets exist does it match the canonical economic identities and construct the common universe.

A strategy candidate must be listed and economically compatible on both exchanges. Unmatched and ambiguous contracts remain in auditable inventory files with explicit reasons. No top-volume, top-50 or diagnostic sample can determine universe membership.

The project does not claim to include Bitget's separate COIN-FUTURES or USDC-FUTURES product catalogs; the strategy's contract scope is USDT-margined linear perpetuals.

## Current development stage

The repository includes:
- Read-only Bitget and MEXC public REST adapters.
- Full per-venue contract-inventory export and qualification reporting.
- Complete common-universe matching by canonical economic identity.
- Full-universe BBO and multi-level depth collection workflows.
- A fail-closed pre-trade profitability gate requiring expected net profit to clear cumulative round-trip frictions.
- One-minute paired screening observations with relaxed low-frequency timestamp checks.
- MEXC contract-count to base-asset quantity normalization.
- Unit tests and GitHub Actions verification.

This remains a data and research foundation—not a profitable or live trading strategy.

## Paper portfolio baseline

The initial simulated portfolio is **10 USDT total**, matching the most recent comparable live paper simulation baseline. It is allocated as 5 USDT margin per venue. With 2x leverage per leg, the maximum target is 10 USDT notional long on the cheaper venue and 10 USDT notional short on the richer venue (20 USDT gross, zero target net notional). This is a simulation-only accounting baseline; minimum order sizes, executable depth, fees and the profitability gate can still reject every candidate. The capital setting does not authorize entries or imply that the strategy is profitable.

## Strategy invariants

- Start from all qualifying USDT-quoted, USDT-settled, linear perpetuals available on each venue.
- Construct the shared intersection only after each venue-specific universe is inventoried.
- Keep full inventory, qualified sets, common universe, observable set and currently eligible set distinct.
- Maintain at most one active underlying spread: short the rich venue and long the cheap venue.
- Equal USDT notional on both legs; 2x leverage per leg; no averaging or pyramiding.
- Select and rotate by expected net value after all frictions.
- Reconcile exchange balances after closure and model capital movements explicitly.
- Keep the research and independent paper ledger auditable and restart-safe.

## Signal and execution interpretation

The signal spread is:

    S = 100 * ln(Bitget_mid / MEXC_mid)

It is not a fill price. If Bitget is richer, entry sells Bitget at its bid and buys MEXC at its ask; reverse the venues if MEXC is richer. PnL must be computed from each leg's executable VWAP, normalized base quantity and actual entry/exit direction.

Bitget USDT-M order quantities and its depth quantities are base units. MEXC order-book quantity fields are contract counts; multiply by each contract's contractSize before comparing depth, sizing or constructing normalized order books.

Each venue receives at most half of total equity as initial margin allocation. At 2x per leg, each leg's notional is at most total portfolio equity, so pair gross notional is at most 2x total equity.

## Low-frequency screening policy

This strategy is not high-frequency. Initial screening defaults are:
- One paired screening observation per asset per minute.
- Maximum screening book age of 120 seconds.
- Maximum cross-venue source timestamp skew of 60 seconds.
- Keep failed-quality observations and record why they failed.
- Distinguish stale data from a book that simply has not changed.

These are opportunity-discovery tolerances, not fill assumptions. A simulated entry or exit requires a separately refreshed paired executable-book snapshot; initial execution-time limits are 15 seconds of book age per venue and 10 seconds of pair timestamp skew.

Convergence must be studied over hours and days as well as shorter periods. Initial comparison horizons are 1h, 4h, 12h, 24h, 3d and 7d. Do not assume that even the largest divergences converge quickly or inevitably.

## Pre-trade profitability gate

The profitability gate is mandatory for any future paper fill. Forecast gross PnL must come from an explicitly out-of-sample-validated forecast for the selected holding horizon, with model and holdout identifiers, a calibration observation count, and a validation report SHA-256 tied to a strictly chronological training/holdout split (including holdout dates, sample count and a predeclared probability-calibration error ceiling); at least one profitable convergence outcome and one adverse-loss outcome, and scenario probabilities summing to one. The forecast is probability-weighted and expressed mark-to-mid before costs. The gate deducts both-leg entry and exit fees, entry and exit VWAP shortfall versus each venue mid, signed funding cash flow, transfer fees, capital opportunity cost, execution delay, capital lockup, cancel/replace costs, legging-risk reserve, emergency-exit reserve, model-uncertainty reserve and other explicit costs. It rejects incomplete or size-mismatched fill pairs, stale books, missing explicit clock-calibration offsets, excessive corrected source-timestamp skew, and any trade whose expected net profit is not strictly greater than the configured hurdle.

VWAP shortfall already includes bid/ask crossing and depth impact; those effects must not be added again as separate spread or impact costs. Price improvement is not credited against adverse shortfall. Positive funding receipts reduce modeled friction; negative funding adds to it.

The repository has the pure gate, an authorization wrapper, and an append-only paper ledger. The ledger accepts only an `AuthorizedPairEntry` whose probability-weighted forecast, both-leg round-trip friction budget, execution-book freshness and strict net-profit hurdle have passed; it persists the decision and all cost components for audit/restart. It rejects raw fills, duplicate IDs and overlapping open spreads. Full paper exits require fresh synchronized books, reversed sides and exact matched base quantities; realized PnL, entry/exit fees, signed funding cash flow and additional costs are persisted in `paper_exit` events. Open/closed state is reconstructed after restart, and a closed position can be followed by a new entry. Funding cash flow and additional exit costs are mandatory explicit inputs when recording a paper exit; a zero value must be supplied deliberately. Independent funding-history ingestion and cross-venue capital-transfer accounting remain unbuilt. The out-of-sample convergence forecast model is also still unbuilt, so no candidate can yet obtain a production-quality authorization. No real orders are possible or permitted.

## Run the workflows

~~~bash
python -m pip install -e ".[dev]"

# Complete per-venue inventories and their common intersection.
python -m exchange_convergence.audit --output-dir audit-output --depth-sample-size 0

# All shared qualifying contracts; max-symbols=0 means no sampling.
python -m exchange_convergence.stream_capture --output-dir bbo-output --duration-seconds 300 --max-symbols 0 --max-source-skew-ms 60000 --max-receive-skew-ms 60000 --max-quote-age-ms 120000 --observation-interval-seconds 60

python -m exchange_convergence.depth_capture --output-dir depth-output --duration-seconds 300 --max-symbols 0 --max-quote-age-ms 120000 --max-source-skew-ms 60000 --observation-interval-seconds 60

# One-symbol public incremental-book protocol canary (diagnostic only).
python -m exchange_convergence.incremental_depth_canary --output-dir incremental-depth-canary-output --duration-seconds 60

# Full shared-universe incremental book capture (public data only).
python -m exchange_convergence.incremental_capture --output-dir incremental-capture-output --duration-seconds 600 --max-symbols 0 --shard-size 40

pytest
~~~

Both capture workflows can also be started through GitHub Actions. A positive max-symbols value is explicitly diagnostic top-N only; zero captures the entire current common universe. The output always includes the full inventory and common-universe files.

## Audit and capture outputs

The public-universe audit creates:
- all_exchange_contract_inventory.csv: all parsed contract rows returned by both broad venue catalog endpoints.
- mexc_country_contract_inventory.csv: separate country-aware MEXC catalog and matching status.
- qualifying_perpetual_inventory.csv: each venue's complete qualifying USDT-linear perpetual set, before matching.
- common_universe.csv: the shared intersection only.
- unmatched_and_quarantined.csv: qualified venue-only contracts and ambiguous identities.
- market_snapshot.csv: paired ticker metrics for all common contracts with usable ticker data.
- ticker_parse_issues.csv: per-symbol missing/malformed ticker fields.
- summary.json and parsed_market_inputs.json.gz: input counts, quality metrics and reproducible parsed inputs.

The depth collector creates:
- venue_contract_inventory.csv: full per-venue inventory and current common-match status.
- common_universe.csv and unmatched_and_ambiguous.csv.
- raw_depth_events.jsonl: raw public depth messages, subscription acknowledgements and errors.
- depth_snapshots.jsonl: parsed full-depth snapshots with native and normalized quantities.
- paired_depth_observations.jsonl: at-most-once-per-minute paired screening observations.
- summary.json: inventory counts, subscription coverage, per-symbol observation coverage and quality results.

## Important data limitations

The current depth collector stores repeated full-depth snapshots. A separate incremental state engine and strict protocol parsers now enforce Bitget UTA v3 seq/pseq and MEXC version continuity. A 60-second BTC canary on both venues passed, including one MEXC depth_commits recovery and exact best-bid/ask agreement with independent REST tickers. The engine is not yet wired into the full-universe collectors or persistent storage. Long-duration historical MEXC order-book archives comparable to Bitget's downloadable futures depth have not been verified. A short live capture proves connectivity only; it does not establish realistic historical fills, convergence probability or profitability.

Minimum turnover and target-notional depth thresholds remain uncalibrated. They must be derived from observed coverage, planned trade size, executable depth and net-cost research rather than arbitrary thresholds.

See STATUS.md, docs/STRATEGY_SPEC.md and docs/RESEARCH_FINDINGS.md.

## Project layout

~~~text
.
├── .github/workflows/
│   ├── incremental-depth-canary.yml
│   ├── incremental-universe-capture.yml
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
│   ├── depth_protocols.py
│   ├── incremental_depth_canary.py
│   ├── incremental_capture.py
│   ├── orderbook.py
│   ├── execution.py
│   ├── profitability.py
│   ├── stream_capture.py
│   ├── models.py
│   ├── signals.py
│   └── universe.py
├── tests/
│   ├── test_adapters.py
│   ├── test_core.py
│   ├── test_profitability.py
│   ├── test_depth_capture.py
│   ├── test_depth_protocols.py
│   ├── test_orderbook.py
│   └── test_stream_capture.py
├── pyproject.toml
└── STATUS.md
~~~

## Non-goals

- No live trading or private trading API integration.
- No real transfer or withdrawal code.
- No claim of profitability before robust out-of-sample and forward-paper evidence.
- No use of other repositories' strategy logic; only general operational lessons may be reused.


## Incremental full-universe capture

The separate incremental capture service is scheduled every 15 minutes in GitHub Actions. Each run captures for 10 minutes and uses 40-symbol shards for Bitget UTA v3 and MEXC futures incremental depth. It rebuilds the full common contract universe, writes compressed raw event and paired-observation journals, hashed checkpoints, health heartbeat and per-symbol status, then publishes a full per-run research bundle—including every one-minute paired observation, protocol events, checkpoints, per-symbol status and the complete operational summary—to a daily GitHub Release (`capture-YYYY-MM-DD`). A compact Actions artifact is retained for seven days as a convenient recent-run copy. Raw WebSocket frames remain excluded from durable releases and are available only in the one-day, explicit manual diagnostic artifact.

The service is public-data-only and fails closed on sequence/version integrity failures. Every scheduled run cold-starts from new exchange-native snapshots; it never trusts an old checkpoint to resume a potentially broken sequence chain. The first 600-second full-universe run passed once on run `46551284607`: all 511 common contracts had valid books on both venues at completion, all 511 passed paired quality at least once, and there were zero reconnects or terminal shard errors. Multi-day reliability and durable daily Release-asset publication still require repeated live verification.


## Incremental capture diagnostics and storage

Production scheduled capture stores compressed protocol/control events, paired observations, SHA-256 checkpoint manifests and per-symbol status. It does not retain every raw WebSocket frame by default, keeping routine run artifacts compact. For a short diagnostic run, pass --record-raw-frames to the CLI or set the record-raw-frames workflow_dispatch input to true; full wire-frame capture should be used sparingly because it can produce very large artifacts.


Operational instructions, failure handling and the full-universe acceptance checklist are documented in [Incremental Capture Operations](docs/INCREMENTAL_CAPTURE_OPERATIONS.md).


### Long-retention evidence

Each scheduled incremental run publishes one ZIP asset per workflow attempt named `exchange-convergence-full-evidence-<run_id>-attempt-<attempt>.zip` to the daily GitHub Release tag `capture-YYYY-MM-DD`. The bundle includes the full `paired_observations.jsonl.gz` time series (all scheduled one-minute samples plus the final acceptance sample), protocol/control journal, hashed checkpoints, per-symbol completion status, the compact final-sample CSV, full run summary and manifest. This is the durable research history; it does not discard the intrarun observations needed for event studies. GitHub documents up to 1,000 assets per release, each under 2 GiB, with no total release-size cap. The separate Actions artifact is only a seven-day convenience copy. Raw WebSocket frames are excluded from durable releases and are available only in the one-day, explicit manual `record-raw-frames` diagnostic artifact.


After the 10-minute observation window, healthy sequence-valid shards close cleanly. Only shards that have invalidated books remain active during the bounded recovery grace so they can rebuild from fresh snapshots; the grace period does not create extra paired observations.


## Consolidated live paper action runner

The single prominent **🚦 LIVE PAPER SIMULATION — ACTION RUNNER** workflow runs every 15 minutes and can also be started manually from GitHub Actions. It combines full-universe public capture, shadow candidate diagnostics, a fail-closed paper-cycle heartbeat, persistent cycle/portfolio state on the `paper-state` branch, and artifact/daily Release reporting. See [the operating guide](docs/LIVE_PAPER_ACTION_RUNNER.md).

**Activation status:** the scheduled/manual runner and durable heartbeat are deployed, but actual strategy entries remain blocked. The current runner books no fills until independent chronological forecast validation, executable paired-fill/friction modelling, funding and transfer-cost reconciliation, and the required authorization object are available. The $10 USDT paper equity therefore remains unchanged; a successful heartbeat is not a profitable strategy or an open position.


## Independent background research

The foreground paper runner no longer needs to wait for research horizons or multi-day validation. It appends quality-passing paired spread observations to the durable `paper-state` branch. A separate hourly and manually triggerable **🧪 CONVERGENCE RESEARCH — BACKGROUND WORKER** evaluates matured 1h, 4h, 12h, 24h, 3d and 7d forward outcomes and publishes an exploratory event-study artifact. It is explicitly descriptive, not a calibrated forecast or entry authorization. See [Background research and faster activation](docs/BACKGROUND_RESEARCH.md).


## Automated funding and executable-depth research

The **🧰 MARKET MICROSTRUCTURE — BACKGROUND RESEARCH** workflow now runs hourly, after completed foreground paper cycles, and manually. It captures full-universe multi-level depth and public contract fee metadata, ingests historical Bitget/MEXC funding observations into a separate persistent `research-state` branch, and calculates $10-per-leg immediate round-trip friction from executable depth and public taker fees. It quarantines extreme cross-venue price-scale mismatches. These are research diagnostics only: they do not bypass the validated forecast and complete-friction authorization required by the production paper ledger. See [the operating guide](docs/MARKET_MICROSTRUCTURE_RESEARCH.md).
