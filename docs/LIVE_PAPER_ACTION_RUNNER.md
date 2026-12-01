# Live Paper Simulation Action Runner

The repository has one consolidated, visually prominent GitHub Actions workflow:
**🚦 LIVE PAPER SIMULATION — ACTION RUNNER** at
`.github/workflows/incremental-universe-capture.yml`.

## Invocation

- Scheduled automatically every 15 minutes (`*/15 * * * *`).
- Manually from GitHub Actions → **🚦 LIVE PAPER SIMULATION — ACTION RUNNER** → **Run workflow**.
- Source-code pushes do not launch long capture cycles; deployment validation remains with the test workflow. This prevents code commits from queuing duplicate ten-minute capture runs.
- A concurrency lock serializes runs so two cycles cannot race the durable paper ledger.

Manual inputs retain the full-universe capture duration (default 600 seconds), recovery grace (default 120 seconds), and an explicit opt-in for short-lived raw WebSocket diagnostics.

## One-run pipeline

1. Restore the durable paper state from the `paper-state` branch.
2. Rebuild and capture the full common Bitget–MEXC USDT-linear perpetual universe using public market data.
3. Build the per-observation shadow ledger and ranked diagnostic candidates.
4. Execute the paper-cycle heartbeat, record candidate counts and rejection reasons, and write a portfolio snapshot.
5. Persist the append-only cycle ledger and portfolio state to `paper-state`.
6. Upload 30-day run evidence and publish the full daily evidence bundle to the GitHub Release.

The `paper-state` branch is machine state, not strategy source. It contains:
- `paper_cycle_events.jsonl`: one idempotent event per workflow run attempt.
- `portfolio_state.json`: persistent paper capital/equity/peak/drawdown heartbeat.
- `latest_cycle_report.json`: latest cycle diagnostics and activation blockers.

## Current activation boundary

This deploys the scheduled/manual operational runner and durable observation/accounting heartbeat. It does **not** yet activate strategy entries. The current cycle deliberately records zero fills and leaves the $10.00 USDT paper equity unchanged because the repository still lacks a validated independent chronological convergence forecast, calibrated target-notional paired execution and friction model, reconciled funding/capital-transfer costs, and the separate authorization object required by `PaperLedger`.

A spread ranking, large mid-price divergence, or successful data-capture run is not an entry authorization. Do not remove the fail-closed boundary merely to make the ledger show trades. Actual simulated entries and exits require the validated authorization and executable paired fills; no private endpoints, real orders, transfers or testnet actions are part of this workflow.

## Acceptance checks

A run is operationally successful only when its job completes, paper-state persistence succeeds, and the artifact contains the cycle report, event ledger, portfolio snapshot, and current capture/shadow evidence. A successful heartbeat is not evidence of profitable strategy performance or of an opened paper position.
