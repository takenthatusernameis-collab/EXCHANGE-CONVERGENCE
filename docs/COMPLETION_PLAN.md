# Exchange Convergence — Completion and Acceptance Plan

**Status date:** 2026-12-03  
**Scope:** Bitget–MEXC public-data-only, single-position convergence paper simulation  
**Repository:** https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE

## 2026-12-03 activation correction

Gate 1 measures sustained collector/infrastructure reliability. It is not a global kill switch for exploratory paper-entry evaluation in current main. The foreground paper runner is active while reliability evidence accumulates. A specific candidate may enter only after the independent forecast, fresh-book, funding, fee/cost, legging-risk, margin, precision-balanced paired-fill, positive-net-value and ledger checks pass. No control is bypassed and the project remains paper-only.

## 1. Completion objective

Complete the existing system as one continuously scheduled, restart-safe, auditable paper strategy. Completion means that the system can independently observe the full eligible common universe, produce a validated candidate-specific forecast, price both legs and their complete round trip from fresh executable depth, account for funding and capital frictions, make ENTER/HOLD/EXIT/SWITCH/NO_TRADE decisions, simulate sequential and partial fills, and persist the resulting portfolio without manual state repair.

A green workflow, a successful heartbeat, a large spread, or a shadow ranking is not strategy activation. A position may be opened only through the validated `AuthorizedPairEntry` path. Missing or stale evidence must produce a specific fail-closed blocker.

## 2. Frozen strategy and safety contract

- Universe: the full intersection of eligible Bitget and MEXC USDT-settled linear perpetuals, matched by contract identity rather than symbol suffix alone.
- Eligibility: active/tradable contract metadata, matching underlying and price scale, current liquidity, synchronized observations, valid sequence/version state and sufficient executable depth.
- Direction: short the relatively rich venue and long the relatively cheap venue.
- Portfolio: one paired underlying position at a time; equal USDT notional legs; no averaging, pyramiding or overlapping spreads.
- Paper account: 100 USDT total simulated initial equity; 50 USDT cash and margin budget per venue; 100 USDT target notional per leg; 2x simulated leverage per leg. The legacy 10 USDT no-trade baseline receives a one-time 90 USDT virtual capital contribution, explicitly excluded from trading P&L. Exchange minimum quantity, available paper balance, depth and risk limits may reduce size or block entry; never silently exceed them.
- Research horizons: 1h, 4h, 12h, 24h, 3d and 7d. The current production authorization path is the 24-hour forecast; other horizons remain research-only until separately validated.
- Switching: `EV_new - C_switch > EV_current_remaining + H_switch`, where the current value is a horizon-matched remaining forecast and switching costs include close/open execution, fees, funding transition, capital movement, delay and unavailable capital.
- Execution: simulated only. No private/authenticated exchange endpoints, testnet orders, real orders, deposits, withdrawals or actual transfers.
- No forced activity: `NO_TRADE` is correct whenever a required gate fails. Do not fabricate fills or manufacture PnL. Missing mandatory fees, funding, contract identity or executable-depth evidence still blocks entry. The empirical P95 execution-delay estimate is optional: calculate it from available synchronized observations, report it as unavailable when no sample exists, and never use its sample count as a paper-entry gate.

## 3. Work plan and hard gates

### Gate 0 — Make the operating schedule and deployment behavior truthful

**Work**
1. Keep one prominent foreground workflow: `🚦 LIVE PAPER SIMULATION — ACTION RUNNER`.
2. Run it every 15 minutes and allow manual dispatch.
3. Do not launch a full 10-minute capture because source files were pushed. Code changes should run CI; the next scheduled cycle or an explicit manual run validates the deployed strategy.
4. Keep the runner and paper-state writer serialized. Preserve compare-before-push protection for both `paper-state` and `research-state`; verify the current-main job-level state-writer lock under an actual scheduled run.
5. Keep auxiliary diagnostics manual-only unless deliberately incorporated into the foreground cycle.
6. Align README, operating guide, workflow YAML and STATUS so schedule, retention and scope agree.

**Acceptance**
- One scheduled foreground cycle at the documented cadence, manual dispatch available, no push-triggered duplicate capture cycles.
- CI runs lint and the complete test suite on pushes and pull requests.
- State writer has one owner at a time; duplicate run attempts remain idempotent and stale state cannot overwrite newer state.
- A run report clearly distinguishes capture success, research success, paper-state persistence and strategy-entry authorization.

### Gate 1 — Prove full-universe market-data reliability

**Work**
1. Rebuild both venue inventories independently and match the full common USDT perpetual intersection on each cycle.
2. Keep the current complete-universe count dynamic; 511 is the latest observed baseline, not a permanent hard-coded universe size.
3. Continue Bitget UTA v3 and MEXC Protobuf book reconstruction with sequence/version validation, fresh exchange-native snapshots after restart, symbol-local recovery, shard recovery and explicit quarantine.
4. Preserve failed-quality observations and per-symbol recovery/error reasons.
5. Keep one-minute paired observations, corrected source-clock offsets, delivery lag, book age and source skew separately observable.
6. Validate recovery across distinct scheduled runs, not just one manually shortened run.

**Acceptance**
- Selected universe equals the complete common eligible universe; no hidden top-N subset.
- Every selected contract has a valid reconstructed book on both venues at final acceptance and both venues have recorded snapshots. Every selected symbol must also have an explicit per-symbol disposition: quality-passed/eligible or quarantined with a reason. Do not treat the current aggregate 20-pair minimum as proof of full-universe quality coverage.
- No terminal shard errors, missing final-sample rows, unresolved sequence gaps or silent symbol drops. Add a regression test that the operational summary cannot report full-universe certification when symbol dispositions are missing.
- Each observation meets the existing 120-second research book-age and 60-second corrected source-skew limits. Pre-trade execution checks remain stricter: 15-second book age and 10-second pair skew.
- At least three distinct scheduled full-universe cycles pass before describing the collector as operationally reliable. Report reconnect rates, recovery latency, coverage and gaps; do not hide failed cycles.

**Known evidence**
- The earlier 10-minute run 46543970876 failed acceptance: MEXC had 422/511 valid/fresh books at completion after three whole-shard disconnects. The 120-second recovery grace and final per-symbol acceptance sample were added afterward.
- Runner run [#206](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/actions/runs/46645116640) subsequently completed every pipeline step successfully. Its incremental capture selected all 511 common contracts, had 511 valid books at end on both venues, 509 unique symbols with at least one quality-passing paired observation, 1,206 quality-pass rows, and no reconnects or integrity failures. The capture's `operational_pass=true` is currently based on a 20-symbol minimum; it is not proof that every selected symbol passed. The two symbols without a quality-passing observation must be identified and explicitly quarantined or the quality coverage gate must be strengthened before full-universe certification.
- The same run's depth capture covered all 511 pairs with 1,512/1,519 paired-depth observations passing; the seven candidate-book refreshes all passed quality. Funding capture completed all 511 pairs with zero errors and 511 current funding records per venue.
- The 24-hour walk-forward forecast passed: 51 training blocks, 22 holdout blocks, 487 training assets, 493 holdout assets, calibration error 0.0096, and holdout Brier score 0.2295 versus a 0.2397 training-base-rate benchmark. Four candidate forecasts were emitted (AXIS, EVAA, INJ, RUNE). Forecast validation is therefore no longer the leading blocker.
- Historical run #206 remained `NO_TRADE` with 10 USDT equity. At that time, the older runner still treated 19/24 scheduled cycles, 1/3 capture days, 3/12 canaries and 1/3 canary days as a global entry blocker. Current main has since separated those rolling infrastructure metrics from candidate-level paper-entry authorization; the metrics remain visible and required for an operational-reliability claim.

### Gate 2 — Accumulate defensible convergence history

**Work**
1. Continue matched, completed UTC daily basis capture for the configured 180-day lookback; preserve listing, delisting, suspension and missing-data records where sources permit.
2. Accumulate quality-passed paired live observations from the foreground cycle and retain their timestamps, contract identity, direction and quality metadata.
3. Evaluate matured forward outcomes at 1h, 4h, 12h, 24h, 3d and 7d. Keep descriptive event-study frequencies separate from forecast probabilities.
4. Prevent repeated unchanged books, overlapping forward windows, stale snapshots or repeated samples from masquerading as independent evidence.
5. Record data coverage and sample maturity by asset, time block, spread stratum and horizon.

**Acceptance**
- Research histories are append-only and idempotent across retries.
- Each outcome is matured using observations strictly after its feature timestamp and uses no future information.
- Daily close basis history is explicitly labeled a basis proxy, not historical executable order-book replay.
- Research reports disclose missingness, coverage, horizon maturity and limitations.

### Gate 3 — Validate the 24-hour forecast independently

**Work**
1. Retain the chronological, non-overlapping block design; training precedes holdout and holdout observations never tune the model.
2. Meet the existing minimums: 30 independent training blocks, 15 independent holdout blocks, at least 20 distinct training assets and 10 distinct holdout assets, and required coverage in each predeclared spread stratum.
3. Validate probability calibration (maximum calibration error 0.10) and require holdout Brier score to beat the predeclared training-base-rate benchmark.
4. Preserve a profitable convergence scenario and an adverse-loss scenario with mutually exclusive probabilities summing to one.
5. Emit model ID, holdout ID, report hash, training cutoff, holdout boundaries, validation timestamp, independent block counts and calibration sample count.
6. Ensure the current candidate observation is exactly the latest screened observation used by the forecast and that rich/cheap venue direction and spread remain within the configured tolerance.
7. Do not convert descriptive event-study frequencies into forecast probabilities.

**Acceptance**
- The report status is `validated_walk_forward_forecast`, `holdout_validated=true`, integrity hash verifies, validation occurred after holdout end, and the report is no older than the existing one-hour authorization limit.
- Every required block, asset, stratum, calibration and baseline test passes.
- Candidate-specific forecast has positive and adverse scenarios and is current.
- Otherwise, entry remains blocked with explicit reasons. Insufficient mature history is a valid result, not a reason to weaken the sample requirements.

### Gate 4 — Prove candidate-specific executable entry and exit economics

**Work**
1. Capture multi-level depth and venue-specific contract metadata across the full common universe; refresh the selected candidate immediately before authorization.
2. Walk both entry books and exact-quantity exit books at the configured 100 USDT per-leg target, subject to minimum order quantities, executable depth and available margin.
3. Model both entry fills and both exit fills with the correct side, venue, quantity, fee tier and synchronized mid benchmark.
4. Retain the conservative taker fee floor; use contract metadata when it is higher. Do not assume maker fills.
5. Enforce 15-second maximum execution-book age, 10-second corrected pair skew, explicit clock calibration offsets and equal matched notional.
6. Model sequential execution, partial fills, delayed/rejected second legs, cancel/replace, hedge exposure, emergency unwind and the possibility that the second leg never fills.
7. Keep spread crossing/depth impact represented once through VWAP shortfall; prohibit double counting.
8. Preserve contract identity and price-scale anomaly quarantine, including the existing extreme mid-ratio checks.
9. Keep the empirical P95 execution-delay estimate as a non-blocking cost diagnostic. Calculate it from available synchronized spread/leg-return observations; when no valid observations exist, mark it unavailable and omit it from modeled expected cost rather than blocking paper entry. Do not treat this estimate as a legging-risk reserve.

**Acceptance**
- The full round-trip friction breakdown contains entry fees, exit fees, entry and exit VWAP shortfall, funding, transfer fees, capital opportunity cost, execution delay, capital lockup, cancel/replace, legging-risk reserve, emergency-exit reserve, model-uncertainty reserve and other costs.
- Missing mandatory fees, funding, contract or executable-depth evidence blocks entry. An unavailable empirical delay estimate is explicitly labelled unavailable and is not a required gate; it is not represented as a measured zero-cost observation.
- Exact quantities are available at both venues for both entry and exit; minimum-size and margin constraints pass.
- A candidate is ranked by probability-weighted expected net economic value after costs and risk, not raw spread or Z-score.
- Expected net profit strictly exceeds the configured positive hurdle.

### Gate 5 — Reconcile funding and cross-venue capital economics

**Work**
1. Capture historical settlement records and current funding estimates for both venues and every candidate.
2. Verify each venue's funding sign, settlement timestamp, interval and next-settlement semantics before calculating cash flow.
3. Retain the existing minimum of eight unique historical settlements per venue/symbol; stale current rates, missing intervals and endpoint errors block authorization.
4. Forecast future settlements from the documented historical distribution, including uncertainty reserves; never assume future funding equals the current rate with certainty.
5. Model pre-funded venue balances, committed margin, available capital, transfer fees, transfer delays, pending/failed simulated transfers and capital opportunity cost.
6. Treat transfer principal as movement of an asset, not a cost; deduct fees and opportunity cost separately. No actual transfer is performed.
7. Review the existing 25% APR capital-cost assumption as an explicit sensitivity input, not a verified market fact. Show the effect of reasonable predeclared alternatives and do not tune the assumption after seeing candidate outcomes.

**Acceptance**
- Funding summary is complete for the candidate's two venues and has zero unaccounted endpoint errors for that candidate.
- At least eight unique valid settlement observations per venue/symbol and a fresh current estimate with verified next-settlement timing.
- Capital required by both legs is available in the paper model and not already committed or pending elsewhere.
- Transfer and opportunity costs are explicitly modeled; missing values block entry.
- Signed funding cash flow is attributed by venue and settlement.

### Gate 6 — Complete the portfolio state machine and ledger

**Work**
1. Connect the validated authorization to the single-position paper ledger.
2. Implement and test ENTER, HOLD, EXIT, SWITCH and NO_TRADE as explicit transitions with deterministic reasons.
3. On entry, record both leg identifiers, direction, matched quantity/notional, modeled fill prices, fee rates, execution timestamps, forecast/holdout IDs, book evidence, funding forecast, cost breakdown and risk reserves.
4. On every subsequent cycle, mark open positions from fresh paired executable exit books and reconciled funding. If exit evidence is unavailable, do not fabricate an unrealized PnL or silently discard the position.
5. Keep the 50% basis-convergence take-profit and economic remaining-value switching. Remove adverse-spread and forced maximum-holding exits. The only stop-loss closes both legs when either leg's net P&L reaches −90% of that leg's actual entry margin; no tighter pair- or leg-level loss stops apply.
6. Switch only when the alternative independently passes the entry gate and its incremental value exceeds the current position's horizon-matched remaining value plus full switching costs and uncertainty hurdle.
7. Persist append-only events, open positions, realized/unrealized attribution, portfolio equity, peak equity, drawdown, venue balances and simulated transfer state.
8. Make run ID plus attempt idempotency explicit; reconcile duplicate attempts and interrupted writes without double booking fills, fees or funding.

**Acceptance**
- Every open position can be reconstructed from ledger events after a clean workflow restart.
- Every close reconciles both legs, funding settlements, fees and realized PnL.
- Partial/failed pair entry cannot become an unhedged phantom position; the recovery path is deterministic and stress-tested.
- No switch is permitted without a validated remaining-value forecast for the current position.
- Portfolio equity changes only from booked modeled cash flows and marked PnL; the heartbeat itself never invents fills or PnL.

### Gate 7 — Integrated paper activation and ongoing evaluation

**Work**
1. Run the entire foreground pipeline end-to-end from restored state through capture, forecast, candidate refresh, authorization, simulated execution, risk/exit management, persistence and artifact publication.
2. Keep the first authorized entries in paper mode only. Preserve all blockers and source evidence in the cycle report.
3. Predeclare the forward evaluation sample and stopping/review criteria before interpreting strategy performance; do not pick them after seeing returns.
4. Track net total-equity return, deployed-margin return and matched-notional return separately, plus drawdown, utilization, trade count, win rate, profit factor, hold duration, convergence captured, gross PnL, fees, funding, slippage, transfer costs, switching contribution and predicted-versus-realized cost error.
5. Compare model predictions and realized paper outcomes by asset, venue direction, horizon, spread stratum and market regime.
6. Keep the project paper-only after activation. Strategy performance never grants permission to use private endpoints or submit real orders.

**Acceptance**
- One complete scheduled cycle can make and persist a legitimate strategy decision from public evidence without manual state editing.
- A legitimate `NO_TRADE` is accepted when no candidate clears all gates.
- An authorized position has a full audit trail and can be exited or switched through the same validated engine.
- Reports distinguish operational reliability, forecast quality, execution-model quality and strategy profitability. No one category substitutes for another.

## 4. Immediate repository actions

1. Correct the foreground schedule to every 15 minutes, matching the documented operating requirement.
2. Remove source-push triggering from the long-running foreground runner; keep CI on push/PR and retain manual dispatch.
3. Publish this plan as the completion checklist and link it from README.
4. Record the current audit findings in STATUS.
5. Inspect and classify the already queued push-triggered runs; do not treat a queued run as a scheduled acceptance test.
6. Inspect the next scheduled full-universe run and its artifact before changing capture parameters.
7. Keep the integrated paper runner active while all evidence accumulates. Gate 1 must pass before claiming sustained full-universe infrastructure reliability, but it is not a global paper-entry kill switch. A specific paper entry requires its own Gates 2–6 evidence and a successful integrated pipeline/ledger authorization.

## 5. Known discrepancies and unresolved items at plan creation

- The foreground workflow currently schedules hourly although README/operating notes and the intended operating model specify every 15 minutes.
- The foreground workflow currently runs on source pushes, producing duplicate long capture runs during rapid commits despite documentation saying pushes should not start the capture cycle.
- The last fully documented full-universe incremental capture (run 46543970876) failed the final operational gate because of whole-shard MEXC disconnect recovery. The later recovery-grace/final-sample change still needs a fresh passing live artifact and repeated scheduled confirmation.
- The latest repository status records 153 tests passing before final documentation changes. The current CI run must be used as the authoritative result for the current commit.
- The current paper runner evaluates candidate-specific paper entries and can open a simulated position only through `AuthorizedPairEntry`; current saved state has not yet demonstrated a live entry.
- The 15-minute cron is a trigger cadence, not a guarantee of 15-minute completed cycles: the foreground job contains a 600-second capture, up to 120 seconds of recovery, a further 300-second depth capture and subsequent research/accounting steps. GitHub concurrency serializes runs; actual start gaps and skipped/replaced pending schedules must be measured and disclosed.
- Legacy run #207 failed closed on both state-branch writes because its restored base SHA became stale while another run persisted newer state. The guard prevented overwriting newer state. Current main contains a dedicated job-level state-writer concurrency group; it still needs verification in a fresh scheduled run. Legacy run #208 was still running when inspected and must not be mistaken for that verification.
- Historical daily closes are basis proxies, not historical executable books. Forward paired-book evidence is required for execution validation.
- Forecast, current book, fee, funding, transfer/capital and sequential-leg gates must be verified from actual artifacts. Code presence and unit tests alone do not prove their live inputs are complete.
- The minimum-profit hurdle has now been aligned to 0.01 USDT in configuration, matching the portfolio execution constant. Keep a regression check so these cannot drift again.

## 6. Completion rule

The project is complete as a live paper simulation only when the complete pipeline can open, manage, close and account for a simulated pair under the frozen strategy contract, with every decision traceable to fresh public evidence and validated forecasts. Until then, the correct status is **operational research runner with strategy activation blocked**, not a profitable or fully deployed convergence strategy.
