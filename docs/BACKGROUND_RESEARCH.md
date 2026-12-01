# Background research and faster paper-simulation activation

The live paper action runner and research validation are intentionally separated.

## Foreground: operational paper runner

`🚦 LIVE PAPER SIMULATION — ACTION RUNNER` remains the single foreground workflow:
- scheduled every 15 minutes or started manually;
- captures fresh public paired books;
- records current spread observations and candidate diagnostics;
- updates the persistent $10 USDT paper portfolio heartbeat;
- appends new observations to `paper-state/research_observations.jsonl`;
- persists the paper ledger and state.

The foreground runner does not wait for multi-hour or multi-day research horizons to mature.

## Background: convergence research worker

`🧪 CONVERGENCE RESEARCH — BACKGROUND WORKER` runs hourly and on manual demand, independently of the foreground workflow. It restores the accumulated paired-observation history and produces an exploratory forward-convergence event-study report for 1h, 4h, 12h, 24h, 3d and 7d horizons.

For each horizon it reports matured sample count, descriptive convergence fraction, adverse spread-expansion fraction and median relative absolute-spread change. Horizon matching uses timestamp search rather than a quadratic scan as history grows. The worker publishes a 30-day artifact and does not modify the paper portfolio.

## What this accelerates

- Observation history starts accumulating immediately rather than waiting for a later research phase.
- Each horizon is evaluated as soon as enough real forward time has elapsed.
- Event-study analysis runs independently while the scheduled/manual paper runner continues.
- The background report makes data maturity and missing evidence visible instead of turning every research requirement into a foreground outage.

## What remains a hard gate

The background event study is descriptive research, not a calibrated forecast. It does not by itself satisfy:
- independent non-overlapping chronological holdout and probability calibration;
- contract-identity / price-scale anomaly quarantine;
- executable depth replay at the configured target notional, including partial fills and sequential-leg risk;
- verified venue fee schedules, funding cash flows and cross-venue capital-transfer opportunity costs;
- the authorization object required by `PaperLedger`.

Those tasks remain explicit research workstreams. They must not be silently relabelled complete or converted into zero-cost assumptions. The runner continues to record and monitor while those checks mature in the background. Actual strategy entries remain fail-closed until the existing profitability gate authorizes them.

## Workflows

- Foreground runner: `.github/workflows/incremental-universe-capture.yml`
- Background worker: `.github/workflows/convergence-background-research.yml`
