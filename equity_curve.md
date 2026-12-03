# Exchange Convergence — live paper equity

**Latest mark (UTC):** 2026-12-03T01:55:57.429678+00:00

![Paper portfolio equity curve](equity_curve.svg)

## Performance summary

| Measure | Latest recorded value |
|---|---:|
| Original starting capital | 10.00 USDT |
| Additional paper capital contributions | 90.00 USDT |
| Total capital funded | 100.00 USDT |
| Latest marked equity | 100.00 USDT |
| Net trading P&L | 0.00 USDT |
| Return on funded capital | 0.00% |
| Maximum recorded drawdown | 0.00% |
| Completed cycle points | 40 |
| Valid equity marks | 40 |
| Open positions at latest valid mark | 0 |
| Latest decision | **NO_TRADE** |

## What the curve means

**No trades have been recorded in these 40 cycles.** Every decision was NO_TRADE, no positions were open, and realized and unrealized P&L remained zero. The 90.00 USDT added in this period is a virtual paper-capital contribution, not trading profit. Capital contributions are excluded from trading P&L and return.

The CSV contains the cycle-by-cycle data. The append-only JSONL history on the paper-state branch is the canonical record; this report and the SVG are presentation views.

- [Open the SVG chart](equity_curve.svg)
- [Open the cycle-by-cycle CSV](equity_curve.csv)
- [Inspect the canonical JSONL ledger](https://github.com/takenthatusernameis-collab/EXCHANGE-CONVERGENCE/blob/paper-state/equity_curve.jsonl)
