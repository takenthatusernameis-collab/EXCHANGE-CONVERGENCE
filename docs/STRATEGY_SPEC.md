# Strategy specification — version 0.1

## Objective and boundary

Test whether temporary relative-price deviations between the same USDT-settled linear perpetual on Bitget and MEXC can be monetized after all trading, funding, execution and capital-friction costs. The system is research and paper simulation only. It must not call private endpoints, submit orders, transfer funds or manage existing bots.

## Universe: membership first, eligibility second

Build the source inventories independently before calculating the intersection. Retrieve the complete contract catalog available through Bitget's USDT-FUTURES product endpoint and the complete MEXC contract catalog. Preserve every returned contract row, including products that are not ultimately eligible; record each venue's native symbol, underlying, quote and settlement currencies, contract type, structure, contract size, quantity/tick increments, minimums, fees, trading status and API availability where supplied.

The strategy-qualified set on each venue consists of USDT-quoted, USDT-settled, linear perpetual contracts. Delivery contracts, inverse/coin-margined products, incompatible settlement structures and non-USDT products remain visible in the raw inventory with explicit non-qualification reasons; they do not enter this strategy's candidate set.

Only after both venue-specific qualified sets have been built should the system create the common universe: the intersection of economically matching qualified contracts on both venues. Match on canonical economic identity (base asset, quote asset, settlement asset, perpetual/delivery type and linear/inverse structure), not raw symbol text. Preserve both venue symbols and native contract specs. Duplicate or ambiguous mappings are quarantined and reported, not guessed. A contract qualified on one venue but absent or ambiguously mapped on the other remains in the unmatched/quarantined inventory.

Do not apply a top-N or turnover ranking cutoff when constructing the common universe. Any diagnostic sample must be explicitly labelled and must not remove assets from the complete inventory, qualified per-venue sets or common-universe dataset.

For each timestamp, compute a separate eligible/observable set. A common listing can remain in the complete universe while being ineligible due to low turnover, stale data, invalid books, thin depth, trading restrictions or inadequate expected net value. Log every exclusion and its measured reason. Reassess eligibility dynamically.

## Spread and trade direction

Signal spread:

    S_t = 100 * ln(mid_Bitget,t / mid_MEXC,t)

Positive values mean Bitget's mid is richer; negative values mean MEXC's mid is richer. Mid-price spread is a signal only. It is not a fill price or guaranteed convergence PnL.

When Bitget is the rich venue, entry sells Bitget at its bid and buys MEXC at its ask. When MEXC is rich, reverse the venues. Closing reverses both sides. Compute actual leg PnL from each leg's normalized base quantity and entry/exit VWAP. Do not infer realized PnL from the change in mid-price spread alone.

Use executable-book walk prices for simulated fills. The book quantities must first be normalized to base-asset units using venue-specific contract metadata. MEXC contract counts must be multiplied by the applicable contractSize; Bitget order quantities and MEXC quantities must not be compared before normalization.

## Sizing and leverage

At most one underlying spread may be open. The two legs have equal USDT notional (within a strict rounding tolerance), opposite directions, and 2x leverage on each leg. No averaging, pyramiding or second asset spread is allowed.

Define total equity E as the sum of exchange cash balances plus marked unrealized PnL, less liabilities. The initial reference allocation is E/2 margin to each exchange. At 2x leverage per leg, each leg's target notional is at most E; the pair's gross notional is at most 2E. Margin and risk constraints on each exchange remain authoritative. Never treat the full portfolio equity as available independently on both venues.

After quantity-step rounding, calculate actual notional on each venue. Reject the pair if the notional mismatch exceeds the configured tolerance or if either leg violates minimum size, minimum notional, risk limits or available balance.

## Signals and estimation

Compare absolute log spread, rolling asset-specific Z-score, and empirical percentile. Candidate lookbacks are 24h, 72h, 7d and 14d. Use only observations available at decision time. Do not assume normality. Use robust statistics and event studies where appropriate.

The strategy must estimate conditional convergence outcomes rather than assuming all observed spread will close. A candidate's expected value should account for probability-weighted convergence, expected time, adverse divergence and execution uncertainty. Do not assume that even the largest divergences converge in seconds or minutes. Estimate outcomes at multiple elapsed-time horizons (for example 1h, 4h, 12h, 24h, 3d and 7d) and report probability of partial/full convergence, time-to-convergence distributions, persistence and adverse divergence. These horizons are research comparisons, not assumed holding periods or promised convergence windows. Until there is enough data to calibrate this model, report descriptive results and scenario bounds; do not fabricate a calibrated probability.

## Entry gate and ranking

For opportunity screening, use a one-minute observation cadence. Initial permissive screening tolerances are maximum book/quote age 120 seconds and maximum cross-venue source-timestamp difference 60 seconds. Keep observations outside these limits with explicit failed-quality flags rather than silently deleting them. Calibrate exchange server clocks and distinguish event time, local receipt time, delivery lag and the age of a last-known unchanged book. Do not treat repeated unchanged book states as independent high-frequency observations.

These relaxed screening tolerances are not fill assumptions. Before a simulated entry or exit, require a separately refreshed paired executable-book snapshot; use an initial execution-time maximum book age of 15 seconds per venue and maximum pair timestamp skew of 10 seconds. Report a failed pre-trade check as unavailable/blocked, not as a fill.

Then compute expected net value after both-leg entry/exit fees, spread and depth costs, funding, legging risk, transfer/rebalancing costs, delay and capital unavailability. The same cost item must not be deducted twice.

The forecast gross PnL supplied to the gate must come from an explicitly out-of-sample-validated model for the selected horizon, carry model and holdout identifiers plus a calibration observation count, include both a profitable convergence outcome and an adverse-loss outcome, and use mutually exclusive scenario probabilities summing to one. Gross PnL is probability-weighted and measured mark-to-mid before costs; a full-convergence target or unweighted best-case scenario is not an acceptable forecast. The round-trip friction breakdown must explicitly include entry fees, exit fees, entry VWAP shortfall, exit VWAP shortfall, signed funding cash flow, transfer fees, capital opportunity cost, execution delay, capital lockup, cancel/replace costs, legging-risk reserve, emergency-exit reserve, model-uncertainty reserve and other costs. Both entry legs and both exit legs must have modeled fills and venue-specific fee rates.

VWAP shortfall versus synchronized mid already captures bid/ask crossing and depth impact. Do not deduct spread crossing or book-walk impact a second time. Price improvement is not credited against adverse shortfall. Funding cash flow is signed: expected receipts reduce friction and expected payments increase it.

The pre-trade gate must fail closed if either book is stale, explicit clock-calibration offsets are not supplied, corrected source timestamps differ by more than the execution limit, entry and exit quantities do not match per leg, any required cost input is missing, or expected net PnL is not strictly greater than the minimum net-profit hurdle. The gate returns an auditable decision/reason and must run immediately before a simulated fill is booked. The only approved-entry wrapper must accept a validated ConvergenceForecast, not a raw spread target or manually asserted expected-PnL scalar. Until an out-of-sample forecast model and paper ledger are implemented, the repository must not create paper positions.

Rank only opportunities that pass the minimum expected-net-profit hurdle. Rank by expected net economic value (and show risk/uncertainty alongside it), not raw spread or Z-score. Keep the selected opportunity single and auditable.

## Exit and switching

Test convergence targets of 50%, 70%, 85% and 95%; an economic exit based on remaining expected net value; and protective exits for adverse spread, maximum holding duration, funding deterioration, liquidity loss, invalid data and operational failures. A fixed holding duration is a protection, not the primary exit objective.

Switch from the current opportunity only when the alternative passes the ordinary entry gate and:

    EV_new - C_switch > EV_current_remaining + H_switch

C_switch includes incremental close/open execution, fees, funding at the transition, capital movement, transfer delays and any capital restrictions. EV_current_remaining is the current position's remaining forward expected value, not its original entry EV or realized PnL. H_switch should account for estimation uncertainty and ranking noise. Compare no-switch, naive EV, fixed-hurdle and uncertainty-adjusted variants.

## Friction and accounting rules

- Entry and exit maker/taker fees per venue and fill.
- Spread crossing and order-book-walk impact, benchmarked to synchronized mid. If fill VWAP already embeds bid/ask and depth impact, do not subtract those same components again.
- Partial fills, sequential leg execution, hedge/legging exposure, cancel/replace delay and rejected-order scenarios.
- Funding cash flows at each venue's actual settlement time and interval. Normalize the sign to cash received/paid for the position; positive funding conventionally means longs pay and shorts receive, subject to adapter verification.
- Transfer/network fees, expected time unavailable, deposit/withdrawal constraints and failed transfer scenarios. Transfer principal is an asset movement, not an expense; fees and capital opportunity costs are expenses.
- Emergency closure and conservative execution buffers.

Keep gross PnL, fees, funding, slippage/impact attribution, transfer fees and opportunity costs as separate ledger fields. Realized execution cannot be estimated from signal prices alone.

## Capital rebalancing

After closing, reconcile balances and realized PnL per exchange. Compute transfers needed to restore the intended equal capital allocation. The simulated transfer state must include pending, delayed, failed and completed movements. The strategy cannot allocate capital that is committed or unavailable. Resume entries only when the two-leg margin and transfer state are sufficient.

## Evaluation and validation

Use chronological training, validation and untouched out-of-sample periods. Preserve historical listings, delistings and suspensions when sources permit. Capture data across the entire common universe; subscription coverage and unavailable symbols must be reported per asset and per venue. Avoid lookahead, survivorship bias, data leakage, unlimited depth, instant/free transfers, unrealistic fill assumptions and committed-capital reuse.

Report total-equity returns, deployed-margin returns and matched-notional returns separately. Include net return, APR method, max drawdown, equity, daily/monthly PnL, trade count, win rate, profit factor, hold duration, convergence captured, gross convergence PnL, fees, funding, slippage, transfer costs, utilization, switches and switch contribution, predicted-vs-realized costs and adverse scenarios.

Results using candles without paired historical order books must be labeled signal/backtest estimates with modeled execution. Only forward paired-book capture can build evidence about both venues' actual depth and execution conditions.
