# Incremental Capture Operations

## Scope and safety boundary

The incremental collector reconstructs public order books for the complete common USDT-linear perpetual universe on Bitget and MEXC. It is a research-data service only. It has no authenticated/private endpoint calls, order placement, transfer, withdrawal or live-trading code.

The existing Classic v2 / MEXC full-depth snapshot capture remains available independently. The incremental service is a separate pipeline and must not be reported as operationally accepted until its run summary passes the full-universe acceptance criteria below.

## Scheduled operation

Workflow: `.github/workflows/incremental-universe-capture.yml`

- Schedule: every 15 minutes.
- Standard capture duration: 600 seconds.
- Universe: `--max-symbols 0` means the complete common intersection; no top-N cap.
- Sharding: 40 contracts per WebSocket shard.
- Reconnect budget: three retries per shard.
- Artifacts: run evidence retained for 90 days.
- Each run starts with fresh exchange-native snapshots. A prior checkpoint is audit evidence only and is never used to resume a sequence/version chain after the process restarts.

GitHub Actions is a periodic runner, not an always-on daemon. A scheduled capture occupies the runner for its configured capture interval and the interval between scheduled starts is 15 minutes. The system can therefore have gaps between runs; those gaps must be retained in any downstream historical study.

## Manual diagnostic run

From a checked-out repository:

```bash
python -m pip install -e .
python -m exchange_convergence.incremental_capture \
  --output-dir incremental-capture-output \
  --duration-seconds 600 \
  --max-symbols 0 \
  --shard-size 40 \
  --max-reconnects 3
```

For a short diagnostic run, `--max-symbols N` may select a subset, but any such run is diagnostic only and cannot pass the full-universe gate. `--record-raw-frames` stores every raw WebSocket frame and can create very large artifacts; keep it off for routine scheduled runs.

## Evidence files

- `summary.json`: universe counts, venue metrics, clock calibration, freshness, paired-observation counts, terminal shard errors and the operational gate.
- `per_symbol_status.json`: final venue book validity, last update time, sequence/version, update count and invalidation reason for every selected common contract.
- `paired_observations.jsonl.gz`: one-minute paired observations, including failed quality observations with reason codes.
- `protocol_events.jsonl.gz`: protocol/control events, REST snapshot and recovery metadata, subscription errors, rate-limit retries and disconnect reasons.
- `checkpoints/*.json.gz`: per-minute snapshots of local reconstructed book state. These are diagnostics, not trusted restart state.
- `checkpoints/manifest.jsonl`: SHA-256 digest, byte size and schema version for each checkpoint.
- `heartbeat.json`: periodic progress and current valid/quality-passing symbol counts.
- `run_started.json`: run ID, source SHA, configuration and cold-start policy.
- Optional `raw_websocket_frames.jsonl.gz`: full wire frames only when explicitly requested.

## Full-universe acceptance

A run may be reported as passing only when all of the following hold:

1. `universe.common_intersection_full == 511` (or the independently rebuilt current complete universe count, if the exchange listings change).
2. `universe.selected_for_capture == universe.common_intersection_full` and `diagnostic_subset == false`.
3. Bitget has a valid and fresh reconstructed book for every common contract at run completion.
4. MEXC has a valid and fresh reconstructed book for every common contract at run completion.
5. Every common contract has at least one paired observation passing screening freshness and corrected source-timestamp-skew gates.
6. Neither venue has terminal shard errors.
7. Per-symbol status explains every non-passing symbol; missing rows or missing artifacts are a failure, never an implicit pass.

A single successful run demonstrates one-run capture coverage. Operational reliability should only be claimed after multiple scheduled runs on distinct intervals have passed and capture gaps, reconnects and recovery rates have been reviewed.

## Failure handling

- Bitget sequence gap, malformed event, unexpected channel or integrity failure: invalidate the affected shard, reconnect and await fresh UTA v3 snapshots. No stale book is publishable during recovery.
- MEXC version gap or stale/reordered frame: attempt a fresh snapshot for the affected symbol, reconcile the triggering update against its version and use a complete public `depth_commits` chain only when the exact bridge is present. Retry with another snapshot if reconciliation fails. Exhausted recovery quarantines only that symbol; the shard continues.
- Socket disconnect or unattributed protocol failure: invalidate the affected shard and reconnect it. If the reconnect budget is exhausted, the terminal error fails the run.
- REST code 510: retry with bounded backoff and preserve the retry event in the journal.
- Stale books, cross-venue source skew or missing books: keep the paired row with explicit quality failure reasons. Do not silently omit bad observations.

Do not reduce the common universe, disable sequence/version checks, increase staleness limits or suppress failures simply to obtain a green workflow. Diagnose the affected symbol/shard and keep the acceptance gate strict.

## Interpretation boundary

A reconstructed book establishes feed-state continuity, not executable liquidity at an arbitrary notional. The independent REST ticker comparison is diagnostic; no unsupported BBO discrepancy threshold is assumed. The incremental capture workflow does not establish convergence strategy profitability. Convergence event studies and independent holdout validation remain separate downstream work.
