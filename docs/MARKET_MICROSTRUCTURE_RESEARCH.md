# Automated market-microstructure research

The **🧰 MARKET MICROSTRUCTURE — BACKGROUND RESEARCH** workflow runs hourly, after each completed foreground live-paper cycle, on relevant code pushes, and manually on demand.

It automates four public-data workstreams:

1. **Full-universe paired depth capture:** subscribes to multi-level Bitget and MEXC books for the common USDT-linear perpetual universe, retaining normalized base quantities and public contract fee metadata.
2. **Funding history and current rates:** retrieves up to 100 historical settlement observations per contract from the public Bitget V3 history endpoint and MEXC funding-history endpoint, plus current funding snapshots. Records are appended idempotently by venue, symbol, record type and source time. Bitget's `nextUpdate` is labelled as a rate-update timestamp, not silently treated as a settlement time; MEXC's `nextSettleTime` is retained as the next settlement. Missing values are retained as missing; funding is never imputed as zero.
3. **Incremental-book protocol canary:** runs a 60-second Bitget UTA v3 / MEXC incremental-book test on BTC, including sequence/version continuity and MEXC depth-commit gap recovery. It is a one-symbol diagnostic, not full-universe certification.
4. **Executable friction diagnostics:** runs immediately after depth capture, while snapshots still satisfy the 15-second execution freshness limit. It walks the current full-depth snapshots for a $10 USDT target on each leg, simulates immediate reversal of the exact base quantities, charges public taker fee rates for entry and exit, and reports immediate round-trip friction. Cross-venue mid-price ratios outside [0.5, 2.0] are quarantined as likely contract-identity or price-scale anomalies.

## Persistent research state

The dedicated `research-state` branch stores:
- `funding_observations.jsonl`: idempotent public historical and current funding observations.
- `latest_funding_summary.json`: coverage and endpoint errors.
- `latest_depth_capture_summary.json`: universe coverage, freshness and clock-calibration evidence.
- `latest_paired_depth_observations.jsonl`: paired top-of-book and depth-aggregate observations.
- `latest_execution_cost_report.json`: target-notional immediate execution-friction diagnostics.

The full raw depth snapshots, incremental protocol frames and per-run details remain available in 30-day Actions artifacts.

## Scope and limits

This worker automates data collection and measured execution diagnostics; it does not pretend that all profitability blockers have been resolved. Immediate round-trip costs are not a convergence forecast. Funding history and current rates do not guarantee future funding or establish the venue's sign convention without adapter reconciliation. Public market data cannot establish the user's actual transfer route, transfer fee, or capital opportunity cost. Sequential-leg latency under changing books still needs forward replay.

The reports are research inputs. They never authorize a paper entry or write to the validated `PaperLedger`. The foreground runner continues to operate independently and records every cycle. No private endpoints, real orders, exchange transfers or testnet actions are used.
