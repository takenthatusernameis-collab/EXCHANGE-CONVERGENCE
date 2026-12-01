# MEXC Futures API compatibility

This repository is paper-only and uses public market-data endpoints. It does not create MEXC API keys, call private account/order endpoints, or submit orders.

## REST host

MEXC announced that the Futures REST API host changed from `https://contract.mexc.com` to `https://api.mexc.com`. Support for the old REST host was discontinued on 19 January 2026. All REST adapters in this repository use the new host.

Official notice: https://www.mexc.com/announcements/article/futures-api-access-domain-update-17827791532974

The Futures WebSocket endpoint remains `wss://contract.mexc.com/edge`; Protobuf is selected with the documented `Trans-Protocol=Protobuf` query parameter.

## WebSocket protocol

MEXC announced that Futures WebSocket market-data pushes would migrate from JSON to Protobuf by **1 December 2026, 10:00 UTC**. The repository connects using:

```text
wss://contract.mexc.com/edge?Trans-Protocol=Protobuf
```

Client uplink messages (subscribe, unsubscribe and PING) remain UTF-8 JSON. Server market-data pushes are raw Protobuf bytes. The parser retains binary source frames as Base64 in the audit stream.

Official notice: https://www.mexc.com/announcements/article/mexc-to-migrate-futures-websocket-market-data-from-json-to-protobuf-17827791539697

Integration guide: https://www.mexc.com/api-docs/futures/websocket-api/protocol-buffers-integration

Schema source, pinned for the current decoder: https://github.com/mexcdevelop/websocket-future-proto/tree/033825833318b4bc3add4481997e9f76005c6483

The decoder uses the official `ContractWrapper` field layout:

| Wrapper field | Protobuf message | Payload fields |
|---:|---|---|
| 2015 | `DepthInfo` | Asks, bids, version and matching-engine timestamp |
| 2016 | `DepthMerge` | Asks, bids, begin/end versions and timestamps |
| 2017 | `TickerDetail` | Per-symbol ticker |

Both depth payload variants are decoded for depth streams. The order-book state machine uses the begin/end range when present; otherwise it applies the single-version sequence rule. The live MEXC incremental canary has already shown that `push.depth` may arrive as `DepthInfo`, so the decoder does not hard-code one depth message type to one channel.

The wrapper also carries `symbol`, `channel` and `ts`. The decoder rejects a missing symbol/channel, wrong payload type, malformed wire data or a sequence range that does not bridge the local book version. It does not infer a symbol from connection order.

## API fee policy

MEXC's API Futures fee schedule effective **1 June 2026, 08:00 UTC** is:

| Fee type | Rate |
|---|---:|
| Maker | 0.06% |
| Taker | 0.08% |

MEXC states that API Futures fees are separate from web/app promotions and apply to Futures pairs excluding Innovation Zone pairs. Since this strategy's simulated entries and exits cross the book, the paper model applies **0.08% as a minimum MEXC taker-fee rate**. Higher contract metadata rates are preserved; lower public metadata rates cannot reduce the floor. The maker floor is also retained for completeness but is not used to price taker fills.

Official notice: https://www.mexc.com/announcements/article/updates-to-api-futures-trading-fees-jun-1-2026-17827791535742

The floor is a conservative public schedule, not an account-specific fee quote. No private fee endpoint is called.

## Live verification

A one-off live smoke run on 1 December 2026, GitHub Actions run `46579302935`, passed both MEXC depth paths:

- Incremental Protobuf canary: valid book, REST snapshot version `44047818945`, last applied version `44047830430`, and no sequence invalidation.
- Full-depth capture: 30 MEXC snapshots, median book age 689 ms, and no missing snapshot symbols in the one-symbol smoke scope.
- Binary market-data evidence: 11,515 MEXC Protobuf frames captured across the canary and full-depth smoke.
- MEXC subscription errors: zero.

This is protocol verification, not a 1,000-contract reliability claim or strategy-profitability validation.

## Fail-closed verification

The unified workflow's MEXC depth canary must demonstrate:

1. successful Protobuf connection and subscription;
2. full snapshot decoding;
3. incremental `DepthMerge` decoding;
4. correct symbol routing;
5. contiguous begin/end version application;
6. recovery or invalidation on a sequence gap.

The full-depth capture and per-symbol quality gates then determine which contracts are eligible. A contract with missing or invalid data is excluded individually; it must not make unrelated valid contracts disappear. If the canary or the minimum eligible-pair threshold fails, the paper portfolio does not open a position.
