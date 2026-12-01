"""One-symbol public live canary for Bitget UTA and MEXC incremental depth."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from pathlib import Path
from decimal import Decimal
from typing import Any

from websockets.asyncio.client import connect

from .adapters import BitgetPublicAdapter, MexcPublicAdapter, PublicRestClient
from .depth_protocols import (
    BookFrame,
    parse_bitget_uta_books,
    parse_mexc_depth_update,
    parse_mexc_rest_depth_snapshot,
    parse_mexc_depth_commits,
    select_mexc_commit_bridge,
)
from .models import Exchange
from .orderbook import IncrementalOrderBook

BITGET_WS_URL = "wss://ws.bitget.com/v3/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge?Trans-Protocol=Protobuf"


def _canary_bitget_adapter() -> BitgetPublicAdapter:
    return BitgetPublicAdapter(
        PublicRestClient(
            base_url="https://api.bitget.com",
            timeout_seconds=5,
            min_request_interval_seconds=0.1,
            max_retries=0,
        )
    )


def _canary_mexc_adapter() -> MexcPublicAdapter:
    return MexcPublicAdapter(
        PublicRestClient(
            base_url="https://api.mexc.com",
            timeout_seconds=5,
            min_request_interval_seconds=0.1,
            max_retries=0,
        )
    )


def synthetic_gap_recovery_self_test() -> dict[str, Any]:
    """Exercise a missing MEXC version and apply its contiguous REST commit bridge."""
    symbol = "BTC_USDT"
    book = IncrementalOrderBook(Exchange.MEXC, symbol)
    BookFrame(
        exchange=Exchange.MEXC, symbol=symbol, action="snapshot",
        bids=(("99", "1"),), asks=(("101", "1"),),
        timestamp_ms=1_000, received_timestamp_ms=1_000, version=100,
    ).apply_to(book)
    commits = tuple(
        BookFrame(
            exchange=Exchange.MEXC, symbol=symbol, action="update",
            bids=((str(Decimal("99") + Decimal(version - 100) / Decimal("10")), "1"),),
            asks=(), timestamp_ms=1_000 + version,
            received_timestamp_ms=1_000 + version,
            version=version, begin_version=version,
        )
        for version in (101, 102)
    )
    recovery_chain = select_mexc_commit_bridge(
        commits, current_version=100, observed_version=103
    )
    for commit in recovery_chain:
        commit.apply_to(book)
    BookFrame(
        exchange=Exchange.MEXC, symbol=symbol, action="update",
        bids=(("99.3", "1"),), asks=(),
        timestamp_ms=1_103, received_timestamp_ms=1_103,
        version=103, begin_version=103,
    ).apply_to(book)
    if not book.valid or book.last_version != 103:
        raise RuntimeError("synthetic_mexc_gap_recovery_did_not_restore_contiguous_book")
    return {
        "passed": True,
        "starting_version": 100,
        "missing_versions": [101, 102],
        "recovered_versions": [frame.version for frame in recovery_chain],
        "final_version": book.last_version,
    }


class RawEventLog:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("w", encoding="utf-8")

    def write(self, row: dict[str, Any]) -> None:
        self.handle.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
        self.handle.flush()

    def close(self) -> None:
        self.handle.close()


def _book_summary(book: IncrementalOrderBook, updates: int) -> dict[str, Any]:
    normalized = book.to_order_book()
    return {
        "exchange": book.exchange.value,
        "symbol": book.symbol,
        "initialized": book.initialized,
        "valid": book.valid,
        "updates_applied": updates,
        "last_version": book.last_version,
        "last_sequence": book.last_sequence,
        "best_bid": str(normalized.best_bid),
        "best_ask": str(normalized.best_ask),
        "exchange_timestamp_ms": normalized.exchange_timestamp_ms,
        "received_timestamp_ms": normalized.received_timestamp_ms,
        "recovery_count": book.recovery_count,
    }


async def _run_bitget(
    symbol: str,
    duration_seconds: int,
    raw: RawEventLog,
) -> tuple[IncrementalOrderBook, dict[str, Any]]:
    book = IncrementalOrderBook(Exchange.BITGET, symbol)
    updates = 0
    started = time.time_ns() // 1_000_000
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration_seconds
    async with connect(
        BITGET_WS_URL,
        open_timeout=5,
        close_timeout=2,
        ping_interval=None,
        max_size=2**23,
        compression=None,
    ) as websocket:
        subscription = {
            "op": "subscribe",
            "args": [{
                "instType": "usdt-futures",
                "topic": "books",
                "symbol": symbol,
            }],
        }
        await websocket.send(json.dumps(subscription, separators=(",", ":")))
        next_ping = loop.time() + 25
        while loop.time() < deadline:
            timeout = min(1.0, max(0.05, next_ping - loop.time()))
            try:
                message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
            except TimeoutError:
                if loop.time() >= next_ping:
                    await websocket.send("ping")
                    next_ping = loop.time() + 25
                continue
            received = time.time_ns() // 1_000_000
            text = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
            raw.write({
                "exchange": "bitget",
                "symbol": symbol,
                "received_timestamp_ms": received,
                "raw_message": text,
            })
            if text == "pong":
                continue
            frame = parse_bitget_uta_books(
                message,
                expected_symbol=symbol,
                received_timestamp_ms=received,
            )
            if frame is None:
                continue
            frame.apply_to(book)
            if frame.action == "update":
                updates += 1
            if not book.valid:
                raise RuntimeError("bitget_book_invalidated")
    if not book.valid or updates == 0:
        raise RuntimeError("bitget_canary_missing_snapshot_or_incremental_updates")
    return book, {
        "started_at_ms": started,
        "completed_at_ms": time.time_ns() // 1_000_000,
        **_book_summary(book, updates),
    }


async def _run_mexc(
    symbol: str,
    duration_seconds: int,
    raw: RawEventLog,
) -> tuple[IncrementalOrderBook, dict[str, Any]]:
    adapter = _canary_mexc_adapter()
    contracts = await asyncio.to_thread(adapter.contracts)
    contract = next((item for item in contracts if item.symbol == symbol), None)
    if contract is None:
        raise ValueError(f"MEXC contract not found in public catalog: {symbol}")
    book = IncrementalOrderBook(
        Exchange.MEXC,
        symbol,
        contract_size_base=contract.contract_size_base,
    )
    queue: asyncio.Queue[BookFrame] = asyncio.Queue(maxsize=50_000)
    loop = asyncio.get_running_loop()
    started = time.time_ns() // 1_000_000
    updates = 0
    buffered_applied = 0
    buffered_ignored_as_pre_snapshot = 0
    depth_commit_recovery_events = 0
    depth_commit_recovery_levels = 0

    async with connect(
        MEXC_WS_URL,
        open_timeout=15,
        close_timeout=3,
        ping_interval=None,
        max_size=2**23,
        compression=None,
    ) as websocket:
        await websocket.send(json.dumps({
            "method": "sub.depth",
            "param": {"symbol": symbol, "compress": False},
        }, separators=(",", ":")))

        async def reader() -> None:
            while True:
                message = await websocket.recv()
                received = time.time_ns() // 1_000_000
                text = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
                raw.write({
                    "exchange": "mexc",
                    "symbol": symbol,
                    "received_timestamp_ms": received,
                    **(
                        {"raw_message_base64": base64.b64encode(message).decode("ascii")}
                        if isinstance(message, bytes)
                        else {"raw_message": text}
                    ),
                })
                frame = parse_mexc_depth_update(
                    message,
                    expected_symbol=symbol,
                    received_timestamp_ms=received,
                )
                if frame is not None:
                    await queue.put(frame)

        reader_task = asyncio.create_task(reader())
        try:
            # Buffer WS events while REST snapshot is in flight. No event is
            # applied until its version can be compared to the snapshot version.
            snapshot_payload = await asyncio.to_thread(
                adapter.client.get_json,
                f"/api/v1/contract/depth/{symbol}",
            )
            snapshot_received_ms = time.time_ns() // 1_000_000
            snapshot = parse_mexc_rest_depth_snapshot(
                snapshot_payload,
                expected_symbol=symbol,
                received_timestamp_ms=snapshot_received_ms,
            )
            snapshot.apply_to(book)
            raw.write({
                "exchange": "mexc",
                "symbol": symbol,
                "event": "rest_snapshot_initialized",
                "received_timestamp_ms": snapshot_received_ms,
                "snapshot_version": snapshot.version,
                "snapshot_exchange_timestamp_ms": snapshot.timestamp_ms,
            })

            next_ping = loop.time() + 15
            deadline = loop.time() + duration_seconds
            while loop.time() < deadline:
                if reader_task.done():
                    await reader_task
                    raise RuntimeError("mexc_websocket_reader_stopped")
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    if loop.time() >= next_ping:
                        await websocket.send('{"method":"ping"}')
                        next_ping = loop.time() + 15
                    continue
                assert frame.version is not None and book.last_version is not None
                if (
                    frame.received_timestamp_ms <= snapshot_received_ms
                    and snapshot.version is not None
                    and frame.version <= snapshot.version
                ):
                    buffered_ignored_as_pre_snapshot += 1
                    continue
                # DepthMerge may aggregate several versions. Its begin version,
                # not its end version, identifies the first update that must bridge
                # the current local book.
                expected_version = book.last_version + 1
                first_version = (
                    frame.begin_version if frame.begin_version is not None else frame.version
                )
                if frame.version < expected_version:
                    raise RuntimeError(
                        f"mexc_stale_or_reordered_update: expected_at_least={expected_version}, "
                        f"observed_end={frame.version}"
                    )
                if first_version > expected_version:
                    missing_count = first_version - expected_version
                    if missing_count > 1000:
                        raise RuntimeError(
                            f"mexc_version_gap_exceeds_commit_window:{missing_count}"
                        )
                    commits_payload = await asyncio.to_thread(
                        adapter.client.get_json,
                        f"/api/v1/contract/depth_commits/{symbol}/1000",
                    )
                    commit_frames = parse_mexc_depth_commits(
                        commits_payload,
                        expected_symbol=symbol,
                        timestamp_ms=frame.timestamp_ms,
                        received_timestamp_ms=time.time_ns() // 1_000_000,
                    )
                    try:
                        recovery_chain = select_mexc_commit_bridge(
                            commit_frames,
                            current_version=book.last_version,
                            observed_version=first_version,
                        )
                    except Exception as exc:
                        available_versions = [
                            commit.version for commit in commit_frames
                            if expected_version <= commit.version < first_version
                        ]
                        raw.write({
                            "exchange": "mexc",
                            "symbol": symbol,
                            "event": "depth_commit_recovery_failed",
                            "expected_versions": list(range(expected_version, first_version)),
                            "available_commit_versions": available_versions,
                            "observed_websocket_begin_version": first_version,
                            "observed_websocket_end_version": frame.version,
                            "error": f"{type(exc).__name__}: {exc}",
                        })
                        raise
                    raw.write({
                        "exchange": "mexc",
                        "symbol": symbol,
                        "event": "depth_commit_recovery",
                        "expected_versions": [commit.version for commit in recovery_chain],
                        "applied_versions": [commit.version for commit in recovery_chain],
                    })
                    for commit in recovery_chain:
                        commit.apply_to(book)
                        depth_commit_recovery_levels += 1
                    depth_commit_recovery_events += 1
                frame.apply_to(book)
                updates += 1
                if frame.received_timestamp_ms <= snapshot_received_ms:
                    buffered_applied += 1
            if not book.valid or updates == 0:
                raise RuntimeError("mexc_canary_missing_snapshot_or_incremental_updates")
        finally:
            reader_task.cancel()
            await asyncio.gather(reader_task, return_exceptions=True)

    return book, {
        "started_at_ms": started,
        "completed_at_ms": time.time_ns() // 1_000_000,
        "rest_snapshot_version": snapshot.version,
        **_book_summary(book, updates),
        "buffered_updates_applied": buffered_applied,
        "depth_commit_recovery_events": depth_commit_recovery_events,
        "depth_commit_recovery_updates_applied": depth_commit_recovery_levels,
        "updates_covered_by_rest_snapshot_version": (
            buffered_ignored_as_pre_snapshot
        ),
    }


async def _ticker_crosscheck(
    bitget_book: IncrementalOrderBook | None,
    mexc_book: IncrementalOrderBook | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if bitget_book is not None and bitget_book.valid:
        try:
            adapter = _canary_bitget_adapter()
            ticker = await asyncio.to_thread(adapter.tickers)
            quote = ticker.get(bitget_book.symbol)
            local = bitget_book.to_order_book()
            result["bitget"] = {
                "ticker_available": quote is not None,
                "book_best_bid": str(local.best_bid),
                "book_best_ask": str(local.best_ask),
            }
            if quote is not None:
                result["bitget"].update({
                    "ticker_bid": str(quote.bid),
                    "ticker_ask": str(quote.ask),
                    "bid_difference_bps": str(
                        abs(local.best_bid / quote.bid - 1) * 10_000
                    ),
                    "ask_difference_bps": str(
                        abs(local.best_ask / quote.ask - 1) * 10_000
                    ),
                    "ticker_timestamp_ms": quote.timestamp_ms,
                    "ticker_received_timestamp_ms": quote.received_timestamp_ms,
                })
        except Exception as exc:
            result["bitget"] = {"error": f"{type(exc).__name__}: {exc}"}
    if mexc_book is not None and mexc_book.valid:
        try:
            adapter = _canary_mexc_adapter()
            ticker = await asyncio.to_thread(adapter.tickers)
            quote = ticker.get(mexc_book.symbol)
            local = mexc_book.to_order_book()
            result["mexc"] = {
                "ticker_available": quote is not None,
                "book_best_bid": str(local.best_bid),
                "book_best_ask": str(local.best_ask),
            }
            if quote is not None:
                result["mexc"].update({
                    "ticker_bid": str(quote.bid),
                    "ticker_ask": str(quote.ask),
                    "bid_difference_bps": str(
                        abs(local.best_bid / quote.bid - 1) * 10_000
                    ),
                    "ask_difference_bps": str(
                        abs(local.best_ask / quote.ask - 1) * 10_000
                    ),
                    "ticker_timestamp_ms": quote.timestamp_ms,
                    "ticker_received_timestamp_ms": quote.received_timestamp_ms,
                })
        except Exception as exc:
            result["mexc"] = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "method": "independent public REST ticker snapshot after WS capture",
        "threshold_configured": False,
        "interpretation": (
            "diagnostic only; no BBO discrepancy threshold is assumed or used to "
            "authorize observations"
        ),
        "venues": result,
    }


async def run_canary(
    output_dir: Path,
    *,
    duration_seconds: int = 60,
    bitget_symbol: str = "BTCUSDT",
    mexc_symbol: str = "BTC_USDT",
) -> dict[str, Any]:
    if duration_seconds < 10 or duration_seconds > 900:
        raise ValueError("duration_seconds must be between 10 and 900")
    output_dir.mkdir(parents=True, exist_ok=True)
    raw = RawEventLog(output_dir / "raw_incremental_depth_events.jsonl")
    started = time.time_ns() // 1_000_000
    try:
        synthetic_recovery = synthetic_gap_recovery_self_test()
    except Exception as exc:
        synthetic_recovery = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
    bitget_result: Any = None
    mexc_result: Any = None
    try:
        results = await asyncio.gather(
            _run_bitget(bitget_symbol, duration_seconds, raw),
            _run_mexc(mexc_symbol, duration_seconds, raw),
            return_exceptions=True,
        )
        bitget_result, mexc_result = results
        bitget_book = bitget_result[0] if not isinstance(bitget_result, Exception) else None
        mexc_book = mexc_result[0] if not isinstance(mexc_result, Exception) else None
        crosscheck = await _ticker_crosscheck(bitget_book, mexc_book)
        errors = {
            venue: f"{type(result).__name__}: {result}"
            for venue, result in (
                ("bitget", bitget_result),
                ("mexc", mexc_result),
            )
            if isinstance(result, Exception)
        }
        if synthetic_recovery.get("passed") is not True:
            errors["synthetic_gap_recovery"] = str(
                synthetic_recovery.get("error", "self_test_failed")
            )
        summary = {
            "started_at_utc_ms": started,
            "completed_at_utc_ms": time.time_ns() // 1_000_000,
            "duration_seconds_requested": duration_seconds,
            "protocols": {
                "bitget": "UTA v3 public topic=books with seq/pseq",
                "mexc": "public sub.depth with REST snapshot version and contiguous updates",
            },
            "bitget": (
                bitget_result[1] if not isinstance(bitget_result, Exception)
                else {"error": errors["bitget"]}
            ),
            "mexc": (
                mexc_result[1] if not isinstance(mexc_result, Exception)
                else {"error": errors["mexc"]}
            ),
            "ticker_crosscheck": crosscheck,
            "synthetic_gap_recovery_self_test": synthetic_recovery,
            "protocol_canary_pass": not errors,
            "errors": errors,
            "limitations": [
                "single-symbol diagnostic only; not a 511-contract validation",
                "Synthetic contiguous MEXC gap recovery is exercised every run; live gaps still require the public depth_commits endpoint to supply the complete missing chain (maximum 1000)",
                "Automatic reconnect and durable local-book checkpoint/restart recovery are not implemented",
                "ticker comparison is diagnostic; no arbitrary discrepancy threshold is applied",
                "no trading, private endpoints or authenticated requests",
            ],
        }
        (output_dir / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n",
            encoding="utf-8",
        )
        return summary
    finally:
        raw.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("incremental-depth-canary-output"))
    parser.add_argument("--duration-seconds", type=int, default=60)
    parser.add_argument("--bitget-symbol", default="BTCUSDT")
    parser.add_argument("--mexc-symbol", default="BTC_USDT")
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(run_canary(
            args.output_dir,
            duration_seconds=args.duration_seconds,
            bitget_symbol=args.bitget_symbol,
            mexc_symbol=args.mexc_symbol,
        ))
    except (OSError, ValueError, TimeoutError) as exc:
        print(f"INCREMENTAL_DEPTH_CANARY_FAILED: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0 if summary["protocol_canary_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
