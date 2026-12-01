# Incremental Capture Operations

## Scope and safety boundary

The incremental collector reconstructs public order books for the complete common USDT-linear perpetual universe on Bitget and MEXC. It is a research-data service only. It has no authenticated/private endpoint calls, order placement, transfer, withdrawal or live-trading code.

The existing Classic v2 / MEXC full-depth snapshot capture remains available independently. The incremental service is a separate pipeline and must not be reported as operationally accepted until its run summary passes the full-universe acceptance criteria below.

## Scheduled operation

Workflow: `.github/workflows/incremental-universe-capture.yml`

- Schedule: every 15 minutes.
- Standard paired-observation window: 600 seconds.
- Standard post-observation shard-recovery grace: 120 seconds; WebSocket streams remain active while reconnected shards reinitialize.
- Universe: `--max-symbols 0` means the complete common intersection; no top-N cap.
- Sharding: 40 contracts per WebSocket shard.
- Reconnect budget: three retries per shard.
- Compact Actions artifact: retained for 7 days. Full per-run evidence is published as an asset on the daily `capture-YYYY-MM-DD` GitHub Release; do not describe the Actions artifact itself as long-retention storage.
- Each run starts with fresh exchange-native snapshots. A prior checkpoint is audit evidence only and is never used to resume a sequence/version chain after the process restarts.

GitHub Actions is a periodic runner, not an always-on daemon. A scheduled capture occupies the runner for its 600-second observation window plus 120-second recovery grace, and the interval between scheduled starts is 15 minutes. The system can therefore have gaps between runs; those gaps must be retained in any downstream historical study.

## Manual diagnostic run

From a checked-out repository:

```bash
python -m pip install -e .
python -m exchange_convergence.incremental_capture \
  --output-dir incremental-capture-output \
  --duration-seconds 600 \
  --max-symbols 0 \
  --shard-size 40 \
  --max-reconnects 3 \
  --recovery-grace-seconds 120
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
3. Bitget has a valid reconstructed book for every common contract at completion and every symbol has a recorded Bitget snapshot.
4. MEXC has a valid reconstructed book for every common contract at completion and every symbol has a recorded MEXC snapshot.
5. Every common contract has at least one paired observation passing the 120-second book-age and 60-second corrected source-skew gates during the run.
6. Neither venue has terminal shard errors.
7. Per-symbol final status explains momentary freshness and final paired-quality failures. Quiet unchanged books may remain sequence-valid even when their last delta receipt is older than 120 seconds; those final observations remain quality-failed rather than being silently reclassified as fresh.
8. The final acceptance sample contains one row per selected common contract; missing rows or missing artifacts are a failure.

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


## Long-retention artifact policy

The durable release archive is published once per run under the day's `capture-YYYY-MM-DD` release. It keeps all one-minute paired observations, protocol/control events, checkpoints, per-symbol status and the complete run summary. The Actions artifact is a seven-day convenience copy containing only the compact final-sample CSV, compressed summary and SHA-256 manifest. Raw WebSocket frames never enter the durable release; a full one-day Actions diagnostic artifact is uploaded only when a manual workflow run explicitly enables `record-raw-frames`.


## Recovery-only grace behavior

The configured observation window is the only period used to emit scheduled paired samples. At its deadline, each sequence-valid shard closes cleanly and stops consuming further market-data updates. A shard with one or more invalid books remains active during the bounded recovery grace and must rebuild those books from new exchange-native snapshots before final acceptance. The grace period therefore restores failed state; it does not extend the research sampling window or continue processing already-healthy streams. End-of-run book ages and paired-quality results remain separately reported.


## Durable daily release archive

The capture job has narrowly scoped `contents: write` permission solely to create or append to a daily GitHub Release. The UTC date determines the tag (`capture-YYYY-MM-DD`); each workflow attempt uploads one uniquely named ZIP; retry attempts use a new suffix rather than overwriting a previously uploaded asset. With a 15-minute schedule there are at most 96 scheduled assets per day, below GitHub's 1,000-assets-per-release limit. Each asset is checked against the 2 GiB per-file limit. The ZIP preserves every one-minute paired observation, protocol/control events, checkpoints, per-symbol status and compact evidence. Raw WebSocket frames are deliberately removed from the durable bundle and remain available only in the explicit one-day diagnostic artifact. A seven-day Actions artifact is kept as a recent-run convenience copy; the daily release is the durable history.
