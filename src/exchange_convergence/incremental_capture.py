"""Sharded, persistent public incremental order-book capture for the full common universe.

Each run starts from fresh exchange-native snapshots. A prior checkpoint is evidence,
not a continuity anchor: a restarted process never resumes a book without a fresh
snapshot and a new verified sequence/version chain.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import gzip
import hashlib
import json
import os
import statistics
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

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
from .stream_capture import ClockCalibration, measure_clock_calibration
from .universe import CommonContract, build_common_universe

BITGET_WS_URL = "wss://ws.bitget.com/v3/ws/public"
MEXC_WS_URL = "wss://contract.mexc.com/edge?Trans-Protocol=Protobuf"
SHARD_SIZE = 40
MIN_OPERATIONAL_QUALITY_PAIRS = 20
SCREEN_MAX_AGE_MS = 120_000
SCREEN_MAX_SOURCE_SKEW_MS = 60_000
OBSERVATION_INTERVAL_SECONDS = 60


def _record_raw_frame(
    raw_frames: "JsonlGzipLog | None",
    row: dict[str, Any],
) -> None:
    """Persist full wire frames only when explicitly enabled for diagnostics."""
    if raw_frames is not None:
        raw_frames.write(row)


class JsonlGzipLog:
    """Single-event-loop gzip JSONL writer with bounded flush frequency."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = gzip.open(path, "wt", encoding="utf-8", compresslevel=5)
        self.count = 0

    def write(self, row: dict[str, Any]) -> None:
        self.handle.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
        self.count += 1
        if self.count % 100 == 0:
            self.handle.flush()

    def flush(self) -> None:
        self.handle.flush()

    def close(self) -> None:
        self.handle.flush()
        self.handle.close()


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _snapshot_covers_mexc_update(frame_version: int, snapshot_version: int) -> bool:
    """A REST snapshot already contains every version at or below its version."""
    return frame_version <= snapshot_version


def _is_mexc_idle_channel_timeout(message: str) -> bool:
    return "more than 60 seconds no response, close the channel" in message


def _buffer_mexc_frame_until_snapshot(
    frame: BookFrame,
    snapshot_versions: dict[str, int | None],
    pending_frames: dict[str, list[BookFrame]],
) -> bool:
    """Buffer pre-snapshot deltas; return True once a symbol has a snapshot."""
    if frame.symbol in snapshot_versions:
        return True
    pending_frames.setdefault(frame.symbol, []).append(frame)
    return False


async def _run_bounded_initializations(
    symbols: list[str],
    initialize: Callable[[str], Awaitable[None]],
    *,
    concurrency: int,
) -> None:
    """Run symbol initialization concurrently with a per-shard worker bound."""
    if concurrency < 1:
        raise ValueError("concurrency must be at least one")
    semaphore = asyncio.Semaphore(concurrency)

    async def run_one(symbol: str) -> None:
        async with semaphore:
            await initialize(symbol)

    async with asyncio.TaskGroup() as task_group:
        for symbol in symbols:
            task_group.create_task(run_one(symbol))


async def _recover_mexc_symbol_from_snapshot(
    *,
    symbol: str,
    book: IncrementalOrderBook,
    triggering_frame: BookFrame,
    snapshot_versions: dict[str, int | None],
    fetch_json: Callable[[str], Awaitable[Any]],
    metrics: dict[str, Any],
    record: Callable[[dict[str, Any]], None],
    shard_id: int,
    max_attempts: int = 2,
) -> bool:
    """Recover one MEXC contract without taking healthy symbols offline.

    Each attempt takes a new full snapshot, which replaces all old local levels.
    If the triggering websocket frame is newer than that snapshot, the exact
    missing depth-commit chain is applied when available. If it is not complete,
    a second snapshot is attempted. Failure quarantines this symbol only.
    """
    if triggering_frame.version is None:
        book.invalidate("mexc_recovery_frame_missing_version")
        snapshot_versions[symbol] = None
        return False

    for attempt in range(1, max_attempts + 1):
        metrics["symbol_resnapshot_attempts"] = (
            metrics.get("symbol_resnapshot_attempts", 0) + 1
        )
        try:
            payload = await fetch_json(f"/api/v1/contract/depth/{symbol}")
            received = _now_ms()
            snapshot = parse_mexc_rest_depth_snapshot(
                payload,
                expected_symbol=symbol,
                received_timestamp_ms=received,
            )
            if snapshot.version is None:
                raise RuntimeError("mexc_resnapshot_missing_version")
            snapshot.apply_to(book)
            snapshot_versions[symbol] = snapshot.version
            record({
                "exchange": "mexc",
                "shard": shard_id,
                "symbol": symbol,
                "event": "symbol_resnapshot",
                "attempt": attempt,
                "snapshot_version": snapshot.version,
                "snapshot_received_timestamp_ms": received,
                "triggering_version": triggering_frame.version,
                "trigger_begin_version": triggering_frame.begin_version,
                "trigger_end_version": triggering_frame.version,
                "raw_payload": payload,
            })

            if triggering_frame.version <= snapshot.version:
                metrics["updates_covered_by_symbol_resnapshot"] = (
                    metrics.get("updates_covered_by_symbol_resnapshot", 0) + 1
                )
                metrics["symbol_resnapshot_successes"] = (
                    metrics.get("symbol_resnapshot_successes", 0) + 1
                )
                return True

            expected_version = book.last_version + 1
            first_version = (
                triggering_frame.begin_version
                if triggering_frame.begin_version is not None
                else triggering_frame.version
            )
            if first_version > expected_version:
                gap = first_version - expected_version
                if gap > 1000:
                    raise RuntimeError(
                        f"mexc_resnapshot_still_behind_trigger:{symbol}:"
                        f"snapshot={book.last_version}:trigger_begin={first_version}:"
                        f"trigger_end={triggering_frame.version}:gap={gap}"
                    )
                commits_payload = await fetch_json(
                    f"/api/v1/contract/depth_commits/{symbol}/1000"
                )
                commits = parse_mexc_depth_commits(
                    commits_payload,
                    expected_symbol=symbol,
                    timestamp_ms=triggering_frame.timestamp_ms,
                    received_timestamp_ms=_now_ms(),
                )
                chain = select_mexc_commit_bridge(
                    commits,
                    current_version=book.last_version,
                    observed_version=first_version,
                )
                for commit in chain:
                    commit.apply_to(book)
                    metrics["depth_commit_updates"] += 1
                metrics["depth_commit_recoveries"] += 1
                record({
                    "exchange": "mexc",
                    "shard": shard_id,
                    "symbol": symbol,
                    "event": "symbol_resnapshot_depth_commit_bridge",
                    "attempt": attempt,
                    "applied_versions": [item.version for item in chain],
                    "trigger_begin_version": first_version,
                    "trigger_end_version": triggering_frame.version,
                    "timestamp_ms": _now_ms(),
                })

            if (
                triggering_frame.version >= book.last_version + 1
                and first_version <= book.last_version + 1
            ):
                triggering_frame.apply_to(book)
                metrics["updates"] += 1
                metrics["symbol_resnapshot_successes"] = (
                    metrics.get("symbol_resnapshot_successes", 0) + 1
                )
                return True

            raise RuntimeError(
                f"mexc_resnapshot_did_not_reconcile_trigger:{symbol}:"
                f"book={book.last_version}:trigger={triggering_frame.version}"
            )
        except Exception as exc:
            book.invalidate(f"mexc_symbol_resnapshot_attempt_failed:{type(exc).__name__}")
            snapshot_versions[symbol] = None
            record({
                "exchange": "mexc",
                "shard": shard_id,
                "symbol": symbol,
                "event": "symbol_resnapshot_attempt_failed",
                "attempt": attempt,
                "triggering_version": triggering_frame.version,
                "error": f"{type(exc).__name__}: {exc}",
                "timestamp_ms": _now_ms(),
            })
            if attempt < max_attempts:
                await asyncio.sleep(0.2 * attempt)

    metrics["symbol_resnapshot_failures"] = (
        metrics.get("symbol_resnapshot_failures", 0) + 1
    )
    record({
        "exchange": "mexc",
        "shard": shard_id,
        "symbol": symbol,
        "event": "symbol_quarantined_after_resnapshot_failure",
        "triggering_version": triggering_frame.version,
        "timestamp_ms": _now_ms(),
    })
    book.invalidate("mexc_symbol_resnapshot_exhausted")
    snapshot_versions[symbol] = None
    return False


def _chunks(items: list[CommonContract], size: int) -> list[list[CommonContract]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def _state_row(book: IncrementalOrderBook) -> dict[str, Any]:
    return {
        "exchange": book.exchange.value,
        "symbol": book.symbol,
        "valid": book.valid,
        "initialized": book.initialized,
        "invalid_reason": book.invalid_reason,
        "last_version": book.last_version,
        "last_sequence": book.last_sequence,
        "exchange_timestamp_ms": book.exchange_timestamp_ms,
        "received_timestamp_ms": book.received_timestamp_ms,
        "applied_updates": book.applied_updates,
        "recovery_count": book.recovery_count,
        "bids": [[str(p), level.quantity_text] for p, level in book.bids.items()],
        "asks": [[str(p), level.quantity_text] for p, level in book.asks.items()],
    }


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _checkpoint(output_dir: Path, books: dict[str, IncrementalOrderBook], stamp: int) -> None:
    payload = {
        "schema_version": 1,
        "created_at_ms": stamp,
        "restart_policy": "cold_reinitialize_from_exchange_snapshot",
        "books": [_state_row(book) for _, book in sorted(books.items())],
    }
    target = output_dir / "checkpoints" / f"books-{stamp}.json.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    with gzip.open(temp, "wt", encoding="utf-8", compresslevel=5) as handle:
        json.dump(payload, handle, separators=(",", ":"), default=str)
        handle.write("\n")
    os.replace(temp, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest_path = output_dir / "checkpoints" / "manifest.jsonl"
    with manifest_path.open("a", encoding="utf-8") as manifest:
        manifest.write(json.dumps({
            "file": target.name,
            "sha256": digest,
            "size_bytes": target.stat().st_size,
            "created_at_ms": stamp,
            "schema_version": 1,
        }, separators=(",", ":")) + "\n")


def _book_flags(
    bitget: IncrementalOrderBook | None,
    mexc: IncrementalOrderBook | None,
    now: int,
    *,
    bitget_clock: ClockCalibration | None = None,
    mexc_clock: ClockCalibration | None = None,
) -> tuple[dict[str, Any], bool]:
    reasons: list[str] = []
    output: dict[str, Any] = {"observed_at_ms": now}
    for venue, book in (("bitget", bitget), ("mexc", mexc)):
        if book is None or not book.valid:
            reasons.append(f"{venue}_book_unavailable")
            output[venue] = {"valid": False}
            continue
        try:
            local = book.to_order_book()
        except Exception as exc:
            reasons.append(f"{venue}_book_unpublishable:{type(exc).__name__}")
            output[venue] = {"valid": False}
            continue
        age = now - (local.received_timestamp_ms or now)
        if age < 0 or age > SCREEN_MAX_AGE_MS:
            reasons.append(f"{venue}_book_age_out_of_range")
        output[venue] = {
            "valid": True,
            "symbol": local.symbol,
            "best_bid": str(local.best_bid),
            "best_ask": str(local.best_ask),
            "mid": str(local.mid_price),
            "exchange_timestamp_ms": local.exchange_timestamp_ms,
            "received_timestamp_ms": local.received_timestamp_ms,
            "age_ms": age,
            "last_version": book.last_version,
            "last_sequence": book.last_sequence,
            "updates_applied": book.applied_updates,
        }
    if output.get("bitget", {}).get("valid") and output.get("mexc", {}).get("valid"):
        bts = output["bitget"]["exchange_timestamp_ms"]
        mts = output["mexc"]["exchange_timestamp_ms"]
        if bitget_clock is not None:
            bts = bitget_clock.to_local_time_ms(bts)
        if mexc_clock is not None:
            mts = mexc_clock.to_local_time_ms(mts)
        skew = abs(bts - mts)
        output["source_timestamp_skew_ms"] = skew
        if skew > SCREEN_MAX_SOURCE_SKEW_MS:
            reasons.append("cross_venue_source_skew_above_screening_limit")
    else:
        output["source_timestamp_skew_ms"] = None
    output["clock_calibration_uncertainty_ms"] = max(
        bitget_clock.uncertainty_ms if bitget_clock else 0,
        mexc_clock.uncertainty_ms if mexc_clock else 0,
    )
    output["quality_pass"] = not reasons
    output["quality_failures"] = reasons
    return output, not reasons


async def _bitget_shard(
    shard_id: int,
    symbols: list[str],
    books: dict[str, IncrementalOrderBook],
    raw: JsonlGzipLog,
    raw_frames: JsonlGzipLog | None,
    observation_deadline: float,
    deadline: float,
    metrics: dict[str, Any],
    max_reconnects: int,
) -> None:
    loop = asyncio.get_running_loop()
    for attempt in range(max_reconnects + 1):
        heartbeat_task: asyncio.Task[None] | None = None
        try:
            async with connect(
                BITGET_WS_URL,
                open_timeout=20,
                close_timeout=5,
                ping_interval=None,
                max_size=2**23,
                compression=None,
            ) as websocket:
                metrics["connections"] += 1
                args = [
                    {"instType": "usdt-futures", "topic": "books", "symbol": symbol}
                    for symbol in symbols
                ]
                await websocket.send(json.dumps({"op": "subscribe", "args": args}))
                last_pong = loop.time()

                async def heartbeat() -> None:
                    while True:
                        await asyncio.sleep(25)
                        await websocket.send("ping")
                        if loop.time() - last_pong > 75:
                            raise RuntimeError("bitget_text_pong_timeout")

                heartbeat_task = asyncio.create_task(heartbeat())
                while loop.time() < deadline:
                    if _shard_ready_for_recovery_retirement(
                        symbols, books, now=loop.time(),
                        observation_deadline=observation_deadline,
                        health_tasks=(heartbeat_task,),
                    ):
                        metrics["retired_after_observation_window"] = True
                        break
                    if heartbeat_task.done():
                        await heartbeat_task
                        raise RuntimeError("bitget_heartbeat_task_stopped")
                    try:
                        message = await asyncio.wait_for(websocket.recv(), timeout=1.0)
                    except TimeoutError:
                        if loop.time() - last_pong > 75:
                            raise RuntimeError("bitget_text_pong_timeout")
                        continue
                    received = _now_ms()
                    text = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
                    if text == "pong":
                        last_pong = loop.time()
                        metrics["pongs"] += 1
                        continue
                    _record_raw_frame(raw_frames, {
                        "exchange": "bitget",
                        "shard": shard_id,
                        "received_timestamp_ms": received,
                        "raw_message": text,
                    })
                    try:
                        envelope = json.loads(text)
                    except json.JSONDecodeError:
                        envelope = {}
                    if envelope.get("event") == "error":
                        arg = envelope.get("arg") or {}
                        failed_symbol = str(arg.get("symbol", ""))
                        if failed_symbol in books:
                            books[failed_symbol].invalidate(
                                f"bitget_subscription_error:{envelope.get('code')}:{envelope.get('msg')}"
                            )
                            metrics["symbol_subscription_errors"] += 1
                            raw.write({
                                "exchange": "bitget",
                                "shard": shard_id,
                                "symbol": failed_symbol,
                                "event": "symbol_subscription_error",
                                "code": envelope.get("code"),
                                "message": envelope.get("msg"),
                                "timestamp_ms": received,
                            })
                            continue
                        raise RuntimeError(
                            f"bitget_unattributed_subscription_error:{envelope}"
                        )
                    try:
                        frame = parse_bitget_uta_books(
                            message, expected_symbol=None, received_timestamp_ms=received
                        )
                    except Exception as exc:
                        metrics["parse_errors"] += 1
                        raise RuntimeError(f"bitget_frame_parse_failure:{exc}") from exc
                    if frame is None:
                        try:
                            event = json.loads(text)
                        except json.JSONDecodeError:
                            event = {}
                        if event.get("event") == "subscribe":
                            metrics["subscription_acks"] += 1
                        continue
                    book = books.get(frame.symbol)
                    if book is None:
                        raise RuntimeError(f"bitget_unexpected_symbol:{frame.symbol}")
                    try:
                        frame.apply_to(book)
                    except Exception as exc:
                        metrics["integrity_failures"] += 1
                        raise RuntimeError(
                            f"bitget_book_integrity_failure:{frame.symbol}:{exc}"
                        ) from exc
                    metrics["snapshots" if frame.action == "snapshot" else "updates"] += (
                        1
                    )
                    metrics["symbols_with_snapshot"].add(frame.symbol)
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    await asyncio.gather(heartbeat_task, return_exceptions=True)
                    heartbeat_task = None
            metrics["shard_completed"] = True
            return
        except asyncio.CancelledError:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            raise
        except Exception as exc:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            metrics["reconnects"] += 1
            raw.write({
                "exchange": "bitget",
                "shard": shard_id,
                "event": "shard_disconnect_or_integrity_failure",
                "attempt": attempt + 1,
                "error": f"{type(exc).__name__}: {exc}",
                "timestamp_ms": _now_ms(),
            })
            for symbol in symbols:
                books[symbol].invalidate("bitget_shard_reconnect_requires_fresh_snapshot")
            if attempt >= max_reconnects or loop.time() >= deadline:
                metrics["terminal_error"] = f"{type(exc).__name__}: {exc}"
                return
            await asyncio.sleep(min(20, 2 ** (attempt + 1)))


async def _mexc_shard(
    shard_id: int,
    contracts: list[CommonContract],
    books: dict[str, IncrementalOrderBook],
    adapter: MexcPublicAdapter,
    rest_semaphore: asyncio.Semaphore,
    subscribe_lock: asyncio.Lock,
    raw: JsonlGzipLog,
    raw_frames: JsonlGzipLog | None,
    observation_deadline: float,
    deadline: float,
    metrics: dict[str, Any],
    max_reconnects: int,
) -> None:
    symbols = [item.mexc.symbol for item in contracts]
    loop = asyncio.get_running_loop()
    for attempt in range(max_reconnects + 1):
        reader_task: asyncio.Task[None] | None = None
        heartbeat_task: asyncio.Task[None] | None = None
        consumer_task: asyncio.Task[None] | None = None
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=100_000)
        try:
            async with connect(
                MEXC_WS_URL,
                open_timeout=20,
                close_timeout=5,
                ping_interval=None,
                max_size=2**23,
                compression=None,
            ) as websocket:
                metrics["connections"] += 1

                last_pong = loop.time()

                async def reader() -> None:
                    nonlocal last_pong
                    while True:
                        try:
                            message = await asyncio.wait_for(websocket.recv(), timeout=1.0)
                        except TimeoutError:
                            if loop.time() - last_pong > 45:
                                raise RuntimeError("mexc_pong_timeout")
                            continue
                        received = _now_ms()
                        text = message.decode("utf-8", errors="replace") if isinstance(message, bytes) else message
                        if text == "ping":
                            await websocket.send("pong")
                            continue
                        if text == "pong":
                            last_pong = loop.time()
                            metrics["pongs"] += 1
                            continue
                        try:
                            heartbeat = json.loads(text)
                        except json.JSONDecodeError:
                            heartbeat = {}
                        if heartbeat.get("method") == "ping":
                            await websocket.send(json.dumps({"method": "pong"}))
                            continue
                        _record_raw_frame(raw_frames, {
                            "exchange": "mexc",
                            "shard": shard_id,
                            "received_timestamp_ms": received,
                            **(
                                {"raw_message_base64": base64.b64encode(message).decode("ascii")}
                                if isinstance(message, bytes)
                                else {"raw_message": text}
                            ),
                        })
                        try:
                            envelope = json.loads(text)
                        except json.JSONDecodeError:
                            envelope = {}
                        if envelope.get("channel") == "rs.error":
                            error_message = str(envelope.get("data", ""))
                            if _is_mexc_idle_channel_timeout(error_message):
                                metrics["idle_channel_timeouts"] += 1
                                raw.write({
                                    "exchange": "mexc",
                                    "shard": shard_id,
                                    "event": "unattributed_idle_channel_timeout",
                                    "message": error_message,
                                    "timestamp_ms": received,
                                })
                                continue
                            failed_symbol = str(envelope.get("symbol", ""))
                            if failed_symbol in books:
                                books[failed_symbol].invalidate(
                                    f"mexc_subscription_error:{envelope.get('data')}"
                                )
                                metrics["symbol_subscription_errors"] += 1
                                raw.write({
                                    "exchange": "mexc",
                                    "shard": shard_id,
                                    "symbol": failed_symbol,
                                    "event": "symbol_subscription_error",
                                    "message": envelope.get("data"),
                                    "timestamp_ms": received,
                                })
                                continue
                            raise RuntimeError(
                                f"mexc_unattributed_subscription_error:{envelope}"
                            )
                        frame = parse_mexc_depth_update(
                            message, expected_symbol=None, received_timestamp_ms=received
                        )
                        if frame is not None:
                            if frame.symbol not in books:
                                raise RuntimeError(f"mexc_unexpected_symbol:{frame.symbol}")
                            try:
                                queue.put_nowait(("frame", frame))
                            except asyncio.QueueFull as exc:
                                metrics["queue_overflows"] = metrics.get("queue_overflows", 0) + 1
                                raise RuntimeError("mexc_depth_event_queue_overflow") from exc
                            metrics["max_queue_depth"] = max(
                                metrics.get("max_queue_depth", 0), queue.qsize()
                            )
                        else:
                            try:
                                ack = json.loads(text)
                            except json.JSONDecodeError:
                                ack = {}
                            if str(ack.get("channel", "")).startswith("rs.sub.depth"):
                                metrics["subscription_acks"] += 1
                            if ack.get("channel") == "pong":
                                last_pong = loop.time()
                                metrics["pongs"] += 1

                async def heartbeat() -> None:
                    while True:
                        await asyncio.sleep(15)
                        await websocket.send('{"method":"ping"}')

                reader_task = asyncio.create_task(reader())
                heartbeat_task = asyncio.create_task(heartbeat())
                # A dedicated consumer continuously reconciles updates while
                # REST snapshots are fetched. Snapshot-ready markers share the
                # same FIFO queue as websocket frames, preserving arrival order.
                snapshot_versions: dict[str, int | None] = {}
                pending_frames: dict[str, list[BookFrame]] = {}

                async def mexc_rest_get_json(path: str) -> Any:
                    payload: Any = None
                    for rate_attempt in range(3):
                        async with rest_semaphore:
                            payload = await asyncio.to_thread(adapter.client.get_json, path)
                        if (
                            isinstance(payload, dict)
                            and str(payload.get("code")) == "510"
                        ):
                            metrics["rate_limit_retries"] += 1
                            raw.write({
                                "exchange": "mexc",
                                "shard": shard_id,
                                "event": "rest_rate_limit_retry",
                                "path": path,
                                "attempt": rate_attempt + 1,
                                "timestamp_ms": _now_ms(),
                            })
                            await asyncio.sleep(2 * (rate_attempt + 1))
                            continue
                        return payload
                    return payload

                symbol_recovery_retry_after_ms: dict[str, int] = {}

                async def apply_frame(frame: BookFrame) -> None:
                    symbol = frame.symbol
                    book = books[symbol]
                    if frame.version is None:
                        raise RuntimeError(f"mexc_missing_version:{symbol}")
                    snapshot_version = snapshot_versions.get(symbol)
                    if snapshot_version is not None and _snapshot_covers_mexc_update(
                        frame.version, snapshot_version
                    ):
                        metrics["buffered_covered_by_snapshot"] += 1
                        return

                    now = _now_ms()
                    if not book.valid or book.last_version is None:
                        if now < symbol_recovery_retry_after_ms.get(symbol, 0):
                            metrics["invalid_symbol_updates_suppressed"] = (
                                metrics.get("invalid_symbol_updates_suppressed", 0) + 1
                            )
                            return
                        recovered = await _recover_mexc_symbol_from_snapshot(
                            symbol=symbol,
                            book=book,
                            triggering_frame=frame,
                            snapshot_versions=snapshot_versions,
                            fetch_json=mexc_rest_get_json,
                            metrics=metrics,
                            record=raw.write,
                            shard_id=shard_id,
                        )
                        if recovered:
                            symbol_recovery_retry_after_ms.pop(symbol, None)
                        else:
                            symbol_recovery_retry_after_ms[symbol] = _now_ms() + 30_000
                        return

                    expected = book.last_version + 1
                    first_version = (
                        frame.begin_version if frame.begin_version is not None else frame.version
                    )
                    if frame.version < expected or first_version > expected:
                        reason = (
                            f"mexc_stale_or_reordered:{symbol}:expected_at_least={expected}:"
                            f"begin={first_version}:end={frame.version}"
                            if frame.version < expected
                            else f"mexc_version_gap:{symbol}:expected={expected}:"
                            f"begin={first_version}:end={frame.version}"
                        )
                        metrics["depth_commit_bridge_failures"] = (
                            metrics.get("depth_commit_bridge_failures", 0) + 1
                        )
                        recovered = await _recover_mexc_symbol_from_snapshot(
                            symbol=symbol,
                            book=book,
                            triggering_frame=frame,
                            snapshot_versions=snapshot_versions,
                            fetch_json=mexc_rest_get_json,
                            metrics=metrics,
                            record=raw.write,
                            shard_id=shard_id,
                        )
                        if recovered:
                            symbol_recovery_retry_after_ms.pop(symbol, None)
                        else:
                            symbol_recovery_retry_after_ms[symbol] = _now_ms() + 30_000
                            raw.write({
                                "exchange": "mexc",
                                "shard": shard_id,
                                "symbol": symbol,
                                "event": "symbol_integrity_failure_quarantined",
                                "reason": reason,
                                "timestamp_ms": _now_ms(),
                            })
                        return

                    frame.apply_to(book)
                    metrics["updates"] += 1

                async def enqueue_control(event: tuple[str, Any]) -> None:
                    while True:
                        if consumer_task is not None and consumer_task.done():
                            await consumer_task
                            raise RuntimeError("mexc_book_consumer_stopped_before_control_event")
                        try:
                            queue.put_nowait(event)
                            metrics["max_queue_depth"] = max(
                                metrics.get("max_queue_depth", 0), queue.qsize()
                            )
                            return
                        except asyncio.QueueFull:
                            await asyncio.sleep(0.01)

                async def consumer() -> None:
                    while True:
                        event_type, payload = await queue.get()
                        if event_type == "stop":
                            return
                        if event_type == "snapshot":
                            symbol, frame, raw_payload, received = payload
                            frame.apply_to(books[symbol])
                            if frame.version is None:
                                raise RuntimeError(f"mexc_snapshot_missing_version:{symbol}")
                            snapshot_versions[symbol] = frame.version
                            raw.write({
                                "exchange": "mexc",
                                "shard": shard_id,
                                "symbol": symbol,
                                "event": "rest_snapshot",
                                "received_timestamp_ms": received,
                                "snapshot_version": frame.version,
                                "snapshot_exchange_timestamp_ms": frame.timestamp_ms,
                                "raw_payload": raw_payload,
                            })
                            metrics["snapshots"] += 1
                            metrics["symbols_with_snapshot"].add(symbol)
                            for buffered in pending_frames.pop(symbol, []):
                                await apply_frame(buffered)
                            continue
                        if event_type == "snapshot_failed":
                            symbol, reason = payload
                            snapshot_versions[symbol] = None
                            books[symbol].invalidate(reason)
                            pending_frames.pop(symbol, None)
                            metrics["snapshot_failures"] += 1
                            raw.write({
                                "exchange": "mexc",
                                "shard": shard_id,
                                "symbol": symbol,
                                "event": "snapshot_failure",
                                "error": reason,
                                "timestamp_ms": _now_ms(),
                            })
                            continue
                        if event_type != "frame":
                            raise RuntimeError(f"unknown_mexc_queue_event:{event_type}")
                        frame = payload
                        if not _buffer_mexc_frame_until_snapshot(
                            frame, snapshot_versions, pending_frames
                        ):
                            metrics["max_pending_frames"] = max(
                                metrics.get("max_pending_frames", 0),
                                sum(len(items) for items in pending_frames.values()),
                            )
                            continue
                        await apply_frame(frame)

                consumer_task = asyncio.create_task(consumer())

                async def initialize_symbol(symbol: str) -> None:
                    if loop.time() >= deadline:
                        return
                    if consumer_task.done():
                        await consumer_task
                        raise RuntimeError("mexc_book_consumer_stopped_during_initialization")
                    if reader_task.done():
                        await reader_task
                        raise RuntimeError("mexc_websocket_reader_stopped_during_initialization")
                    async with subscribe_lock:
                        if loop.time() >= deadline:
                            return
                        await websocket.send(json.dumps({
                            "method": "sub.depth",
                            "param": {"symbol": symbol, "compress": False},
                        }, separators=(",", ":")))
                        metrics["subscription_requests"] += 1
                        await asyncio.sleep(0.05)
                    try:
                        payload = await mexc_rest_get_json(
                            f"/api/v1/contract/depth/{symbol}"
                        )
                        received = _now_ms()
                        frame = parse_mexc_rest_depth_snapshot(
                            payload, expected_symbol=symbol, received_timestamp_ms=received
                        )
                        await enqueue_control(("snapshot", (symbol, frame, payload, received)))
                    except Exception as exc:
                        await enqueue_control((
                            "snapshot_failed",
                            (symbol, f"{type(exc).__name__}: {exc}"),
                        ))

                # Fan out symbol initialization so all eight shared REST slots can
                # be used during reconnect. The shared REST semaphore and request
                # pacer remain authoritative across every MEXC shard.
                await _run_bounded_initializations(
                    symbols, initialize_symbol, concurrency=8
                )

                while loop.time() < deadline:
                    if _shard_ready_for_recovery_retirement(
                        symbols, books, now=loop.time(),
                        observation_deadline=observation_deadline,
                        health_tasks=(reader_task, heartbeat_task, consumer_task),
                    ):
                        metrics["retired_after_observation_window"] = True
                        break
                    if reader_task.done():
                        await reader_task
                        raise RuntimeError("mexc_websocket_reader_stopped")
                    if heartbeat_task is not None and heartbeat_task.done():
                        await heartbeat_task
                        raise RuntimeError("mexc_heartbeat_task_stopped")
                    if consumer_task.done():
                        await consumer_task
                        raise RuntimeError("mexc_book_consumer_stopped")
                    await asyncio.sleep(0.5)

                if reader_task.done():
                    await reader_task
                    raise RuntimeError("mexc_websocket_reader_stopped_at_deadline")
                if heartbeat_task.done():
                    await heartbeat_task
                    raise RuntimeError("mexc_heartbeat_task_stopped_at_deadline")
                if consumer_task.done():
                    await consumer_task
                    raise RuntimeError("mexc_book_consumer_stopped_at_deadline")
                reader_task.cancel()
                await asyncio.gather(reader_task, return_exceptions=True)
                reader_task = None
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    await asyncio.gather(heartbeat_task, return_exceptions=True)
                    heartbeat_task = None
                await enqueue_control(("stop", None))
                await consumer_task
                consumer_task = None
            metrics["shard_completed"] = True
            return
        except asyncio.CancelledError:
            if reader_task is not None:
                reader_task.cancel()
                await asyncio.gather(reader_task, return_exceptions=True)
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            if consumer_task is not None:
                consumer_task.cancel()
                await asyncio.gather(consumer_task, return_exceptions=True)
            raise
        except Exception as exc:
            if reader_task is not None:
                reader_task.cancel()
                await asyncio.gather(reader_task, return_exceptions=True)
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            if consumer_task is not None:
                consumer_task.cancel()
                await asyncio.gather(consumer_task, return_exceptions=True)
            metrics["reconnects"] += 1
            raw.write({
                "exchange": "mexc",
                "shard": shard_id,
                "event": "shard_disconnect_or_integrity_failure",
                "attempt": attempt + 1,
                "error": f"{type(exc).__name__}: {exc}",
                "timestamp_ms": _now_ms(),
            })
            for symbol in symbols:
                books[symbol].invalidate("mexc_shard_reconnect_requires_fresh_snapshot")
            if attempt >= max_reconnects or loop.time() >= deadline:
                metrics["terminal_error"] = f"{type(exc).__name__}: {exc}"
                return
            await asyncio.sleep(min(20, 2 ** (attempt + 1)))



def _shard_ready_for_recovery_retirement(
    symbols: list[str],
    books: dict[str, IncrementalOrderBook],
    *,
    now: float,
    observation_deadline: float,
    health_tasks: tuple[asyncio.Task[Any] | None, ...] = (),
) -> bool:
    """Retire a shard only when its books and its stream/consumer tasks are healthy."""
    if now < observation_deadline or not symbols:
        return False
    if any(task is not None and task.done() for task in health_tasks):
        return False
    return all(symbol in books and books[symbol].valid for symbol in symbols)


def _new_metrics() -> dict[str, Any]:
    return {
        "connections": 0,
        "reconnects": 0,
        "subscription_requests": 0,
        "subscription_acks": 0,
        "snapshots": 0,
        "snapshot_failures": 0,
        "rate_limit_retries": 0,
        "idle_channel_timeouts": 0,
        "updates": 0,
        "depth_commit_recoveries": 0,
        "depth_commit_updates": 0,
        "depth_commit_bridge_failures": 0,
        "symbol_resnapshot_attempts": 0,
        "symbol_resnapshot_successes": 0,
        "symbol_resnapshot_failures": 0,
        "updates_covered_by_symbol_resnapshot": 0,
        "invalid_symbol_updates_suppressed": 0,
        "buffered_covered_by_snapshot": 0,
        "pongs": 0,
        "parse_errors": 0,
        "integrity_failures": 0,
        "symbol_subscription_errors": 0,
        "symbols_with_snapshot": set(),
        "shard_completed": False,
        "retired_after_observation_window": False,
    }


async def _ticker_crosscheck(
    bitget_adapter: BitgetPublicAdapter,
    mexc_adapter: MexcPublicAdapter,
    common: list[CommonContract],
    bitget_books: dict[str, IncrementalOrderBook],
    mexc_books: dict[str, IncrementalOrderBook],
) -> dict[str, Any]:
    try:
        bitget_tickers = await asyncio.to_thread(bitget_adapter.tickers)
    except Exception as exc:
        bitget_tickers = {}
        bitget_error = f"{type(exc).__name__}: {exc}"
    else:
        bitget_error = None
    try:
        mexc_tickers = await asyncio.to_thread(mexc_adapter.tickers)
    except Exception as exc:
        mexc_tickers = {}
        mexc_error = f"{type(exc).__name__}: {exc}"
    else:
        mexc_error = None

    per_venue: dict[str, Any] = {}
    for venue, tickers, books in (
        ("bitget", bitget_tickers, bitget_books),
        ("mexc", mexc_tickers, mexc_books),
    ):
        diffs: list[float] = []
        matched = 0
        time_aligned = 0
        for symbol, book in books.items():
            quote = tickers.get(symbol)
            if quote is None or not book.valid:
                continue
            try:
                local = book.to_order_book()
            except Exception:
                continue
            if abs(local.received_timestamp_ms - quote.received_timestamp_ms) > 5_000:
                continue
            time_aligned += 1
            bid_diff = abs(float(local.best_bid / quote.bid - 1) * 10_000)
            ask_diff = abs(float(local.best_ask / quote.ask - 1) * 10_000)
            diffs.extend((bid_diff, ask_diff))
            matched += 1
        per_venue[venue] = {
            "tickers_received": len(tickers),
            "time_aligned_books": time_aligned,
            "matched_symbols": matched,
            "median_absolute_bbo_difference_bps": statistics.median(diffs) if diffs else None,
            "p95_absolute_bbo_difference_bps": (
                sorted(diffs)[int(0.95 * (len(diffs) - 1))] if diffs else None
            ),
            "ticker_error": bitget_error if venue == "bitget" else mexc_error,
        }
    return {
        "method": "independent public REST ticker response; compare only local books received within 5 seconds",
        "threshold_configured": False,
        "venues": per_venue,
    }


def _operational_gate(
    *,
    full_count: int,
    selected_count: int,
    bitget_snapshots: int,
    mexc_snapshots: int,
    bitget_valid: int,
    mexc_valid: int,
    quality_pass_unique_symbols: int,
    terminal_shard_errors: dict[str, list[str]],
) -> dict[str, bool]:
    """Evaluate full-universe capture integrity independently of momentary eligibility.

    Per-observation freshness and timestamp skew remain strict. Contracts with
    missing, stale, shallow or otherwise invalid books are excluded individually;
    they do not invalidate the entire cross-sectional capture. The cycle requires
    at least MIN_OPERATIONAL_QUALITY_PAIRS usable pairs on both venues. Shard
    failures remain visible in diagnostics and reduce the eligible set. A quiet
    contract can retain a sequence-valid book without a recent delta; that state
    is reported separately in fresh_books_at_end and pair-quality diagnostics.
    """
    return {
        "complete_common_universe_selected": full_count > 0 and selected_count == full_count,
        "minimum_bitget_depth_coverage_met": bitget_snapshots >= MIN_OPERATIONAL_QUALITY_PAIRS,
        "minimum_mexc_depth_coverage_met": mexc_snapshots >= MIN_OPERATIONAL_QUALITY_PAIRS,
        "minimum_bitget_valid_books_met": bitget_valid >= MIN_OPERATIONAL_QUALITY_PAIRS,
        "minimum_mexc_valid_books_met": mexc_valid >= MIN_OPERATIONAL_QUALITY_PAIRS,
        "minimum_quality_passing_pair_count_met": (
            quality_pass_unique_symbols >= MIN_OPERATIONAL_QUALITY_PAIRS
        ),
    }


async def run_capture(
    output_dir: Path,
    *,
    duration_seconds: int = 600,
    max_symbols: int = 0,
    shard_size: int = SHARD_SIZE,
    max_reconnects: int = 3,
    record_raw_frames: bool = False,
    recovery_grace_seconds: int = 120,
) -> dict[str, Any]:
    if not 60 <= duration_seconds <= 1800:
        raise ValueError("duration_seconds must be between 60 and 1800")
    if shard_size < 1 or shard_size > 40:
        raise ValueError("shard_size must be between 1 and 40")
    if max_symbols < 0 or max_reconnects < 0:
        raise ValueError("max_symbols and max_reconnects cannot be negative")
    if recovery_grace_seconds < 0 or recovery_grace_seconds > 300:
        raise ValueError("recovery_grace_seconds must be between 0 and 300")

    output_dir.mkdir(parents=True, exist_ok=True)
    raw = JsonlGzipLog(output_dir / "protocol_events.jsonl.gz")
    raw_frames = (
        JsonlGzipLog(output_dir / "raw_websocket_frames.jsonl.gz")
        if record_raw_frames else None
    )
    paired = JsonlGzipLog(output_dir / "paired_observations.jsonl.gz")
    started = _now_ms()
    _atomic_json(output_dir / "run_started.json", {
        "started_at_utc_ms": started,
        "github_run_id": os.getenv("GITHUB_RUN_ID"),
        "github_sha": os.getenv("GITHUB_SHA"),
        "requested_duration_seconds": duration_seconds,
        "max_symbols": max_symbols,
        "shard_size": shard_size,
        "restart_policy": "fresh_exchange_snapshots_required_on_every_run",
        "record_raw_frames": record_raw_frames,
        "recovery_grace_seconds": recovery_grace_seconds,
    })
    bitget_adapter = BitgetPublicAdapter()
    mexc_adapter = MexcPublicAdapter(PublicRestClient(
        base_url="https://api.mexc.com",
        timeout_seconds=10.0,
        min_request_interval_seconds=0.25,
        max_retries=1,
    ))
    rest_semaphore = asyncio.Semaphore(8)
    mexc_subscribe_lock = asyncio.Lock()
    try:
        bitget_contracts = await asyncio.to_thread(bitget_adapter.contracts)
        mexc_contracts = await asyncio.to_thread(mexc_adapter.contracts)
        universe = build_common_universe(bitget_contracts, mexc_contracts)
        bitget_clock = await asyncio.to_thread(
            measure_clock_calibration, bitget_adapter, Exchange.BITGET, sample_count=5
        )
        mexc_clock = await asyncio.to_thread(
            measure_clock_calibration, mexc_adapter, Exchange.MEXC, sample_count=5
        )
        common = list(universe.common)
        common.sort(key=lambda item: item.base_asset)
        full_count = len(common)
        if max_symbols:
            common = common[:max_symbols]
        if not common:
            raise RuntimeError("common_universe_empty")
        bitget_books = {
            item.bitget.symbol: IncrementalOrderBook(Exchange.BITGET, item.bitget.symbol)
            for item in common
        }
        mexc_books = {
            item.mexc.symbol: IncrementalOrderBook(
                Exchange.MEXC,
                item.mexc.symbol,
                contract_size_base=item.mexc.contract_size_base,
            )
            for item in common
        }
        bitget_shards = _chunks(common, shard_size)
        mexc_shards = _chunks(common, shard_size)
        observation_deadline = asyncio.get_running_loop().time() + duration_seconds
        stream_deadline = observation_deadline + recovery_grace_seconds
        bitget_metrics = [_new_metrics() for _ in bitget_shards]
        mexc_metrics = [_new_metrics() for _ in mexc_shards]
        tasks = [
            asyncio.create_task(_bitget_shard(
                i, [item.bitget.symbol for item in shard], bitget_books,
                raw, raw_frames, observation_deadline, stream_deadline,
                bitget_metrics[i], max_reconnects,
            ))
            for i, shard in enumerate(bitget_shards)
        ]
        tasks.extend(
            asyncio.create_task(_mexc_shard(
                i, shard, mexc_books, mexc_adapter, rest_semaphore, mexc_subscribe_lock,
                raw, raw_frames, observation_deadline, stream_deadline,
                mexc_metrics[i], max_reconnects,
            ))
            for i, shard in enumerate(mexc_shards)
        )

        observation_count = 0
        quality_pass_count = 0
        quality_pass_symbols: set[str] = set()
        next_observation = asyncio.get_running_loop().time() + OBSERVATION_INTERVAL_SECONDS
        while asyncio.get_running_loop().time() < observation_deadline:
            await asyncio.sleep(min(1.0, max(0.05, next_observation - asyncio.get_running_loop().time())))
            now_loop = asyncio.get_running_loop().time()
            if now_loop < next_observation:
                continue
            stamp = _now_ms()
            for item in common:
                row, passed = _book_flags(
                    bitget_books.get(item.bitget.symbol),
                    mexc_books.get(item.mexc.symbol),
                    stamp,
                    bitget_clock=bitget_clock,
                    mexc_clock=mexc_clock,
                )
                row.update({
                    "base_asset": item.base_asset,
                    "bitget_symbol": item.bitget.symbol,
                    "mexc_symbol": item.mexc.symbol,
                })
                paired.write(row)
                observation_count += 1
                quality_pass_count += int(passed)
                if passed:
                    quality_pass_symbols.add(item.base_asset)
            _checkpoint(output_dir, bitget_books, stamp)
            _checkpoint(output_dir, mexc_books, stamp)
            _atomic_json(output_dir / "heartbeat.json", {
                "observed_at_ms": stamp,
                "elapsed_seconds": int(stamp - started) // 1000,
                "selected_symbols": len(common),
                "bitget_valid_books": sum(book.valid for book in bitget_books.values()),
                "mexc_valid_books": sum(book.valid for book in mexc_books.values()),
                "paired_observation_rows": observation_count,
                "paired_quality_pass_rows": quality_pass_count,
                "paired_quality_pass_unique_symbols": len(quality_pass_symbols),
            })
            print(
                f"CAPTURE_HEARTBEAT elapsed={int(stamp - started) // 1000}s "
                f"bitget_valid={sum(book.valid for book in bitget_books.values())}/{len(common)} "
                f"mexc_valid={sum(book.valid for book in mexc_books.values())}/{len(common)} "
                f"paired_quality_symbols={len(quality_pass_symbols)}/{len(common)}",
                flush=True,
            )
            next_observation += OBSERVATION_INTERVAL_SECONDS
        # Healthy shards retire cleanly once the observation window closes.
        # Only shards with invalid books remain live during recovery grace, so
        # they can rebuild from exchange-native snapshots without competing
        # with full-universe post-window market-data processing.
        await asyncio.gather(*tasks, return_exceptions=True)

        final_acceptance_at = _now_ms()
        final_quality_pass_symbols: set[str] = set()
        final_quality_failures: dict[str, list[str]] = {}
        final_quality_pass_rows = 0
        final_status_by_base: dict[str, dict[str, Any]] = {}
        for item in common:
            row, passed = _book_flags(
                bitget_books.get(item.bitget.symbol),
                mexc_books.get(item.mexc.symbol),
                final_acceptance_at,
                bitget_clock=bitget_clock,
                mexc_clock=mexc_clock,
            )
            row.update({
                "base_asset": item.base_asset,
                "bitget_symbol": item.bitget.symbol,
                "mexc_symbol": item.mexc.symbol,
                "observation_type": "run_final_acceptance",
            })
            paired.write(row)
            final_status_by_base[item.base_asset] = row
            if passed:
                final_quality_pass_symbols.add(item.base_asset)
                final_quality_pass_rows += 1
            else:
                final_quality_failures[item.base_asset] = row["quality_failures"]

        _checkpoint(output_dir, bitget_books, final_acceptance_at)
        _checkpoint(output_dir, mexc_books, final_acceptance_at)
        _atomic_json(output_dir / "heartbeat.json", {
            "observed_at_ms": final_acceptance_at,
            "elapsed_seconds": int(final_acceptance_at - started) // 1000,
            "selected_symbols": len(common),
            "bitget_valid_books": sum(book.valid for book in bitget_books.values()),
            "mexc_valid_books": sum(book.valid for book in mexc_books.values()),
            "final_acceptance_quality_pass_symbols": len(final_quality_pass_symbols),
            "final_acceptance_quality_fail_symbols": len(final_quality_failures),
            "state": "final_acceptance_sample_written",
        })
        raw.flush()
        paired.flush()

        ticker_check = await _ticker_crosscheck(
            bitget_adapter, mexc_adapter, common, bitget_books, mexc_books
        )
        bitget_snapshots = sum(len(m["symbols_with_snapshot"]) for m in bitget_metrics)
        mexc_snapshots = sum(len(m["symbols_with_snapshot"]) for m in mexc_metrics)
        bitget_valid = sum(book.valid for book in bitget_books.values())
        mexc_valid = sum(book.valid for book in mexc_books.values())
        completed_at = _now_ms()
        bitget_fresh = sum(
            book.valid and book.received_timestamp_ms is not None
            and 0 <= completed_at - book.received_timestamp_ms <= SCREEN_MAX_AGE_MS
            for book in bitget_books.values()
        )
        mexc_fresh = sum(
            book.valid and book.received_timestamp_ms is not None
            and 0 <= completed_at - book.received_timestamp_ms <= SCREEN_MAX_AGE_MS
            for book in mexc_books.values()
        )
        shard_errors = {
            "bitget": [m["terminal_error"] for m in bitget_metrics if m.get("terminal_error")],
            "mexc": [m["terminal_error"] for m in mexc_metrics if m.get("terminal_error")],
        }
        operational_gate = _operational_gate(
            full_count=full_count,
            selected_count=len(common),
            bitget_snapshots=bitget_snapshots,
            mexc_snapshots=mexc_snapshots,
            bitget_valid=bitget_valid,
            mexc_valid=mexc_valid,
            quality_pass_unique_symbols=len(
                quality_pass_symbols | final_quality_pass_symbols
            ),
            terminal_shard_errors=shard_errors,
        )
        summary = {
            "schema_version": 1,
            "started_at_utc_ms": started,
            "completed_at_utc_ms": completed_at,
            "duration_seconds_requested": duration_seconds,
            "recovery_grace_seconds": recovery_grace_seconds,
            "record_raw_frames": record_raw_frames,
            "event_journal_mode": (
                "full_wire_frames_and_protocol_events"
                if record_raw_frames else "protocol_events_only"
            ),
            "github_run_id": os.getenv("GITHUB_RUN_ID"),
            "github_sha": os.getenv("GITHUB_SHA"),
            "universe": {
                "bitget_source_contracts": len(bitget_contracts),
                "mexc_source_contracts": len(mexc_contracts),
                "common_intersection_full": full_count,
                "selected_for_capture": len(common),
                "diagnostic_subset": bool(max_symbols),
                "unmatched_bitget": len(universe.unmatched_bitget),
                "unmatched_mexc": len(universe.unmatched_mexc),
                "ambiguous_identities": len(universe.ambiguous_keys),
            },
            "clock_calibration": {
                "bitget": {
                    "offset_ms": bitget_clock.offset_ms,
                    "round_trip_ms": bitget_clock.round_trip_ms,
                    "uncertainty_ms": bitget_clock.uncertainty_ms,
                },
                "mexc": {
                    "offset_ms": mexc_clock.offset_ms,
                    "round_trip_ms": mexc_clock.round_trip_ms,
                    "uncertainty_ms": mexc_clock.uncertainty_ms,
                },
            },
            "sharding": {
                "shard_size": shard_size,
                "bitget_shards": len(bitget_shards),
                "mexc_shards": len(mexc_shards),
                "bitget_recommended_under_50": shard_size < 50,
            },
            "bitget": {
                "symbols_with_snapshot": bitget_snapshots,
                "valid_books_at_end": bitget_valid,
                "fresh_books_at_end": bitget_fresh,
                "updates": sum(m["updates"] for m in bitget_metrics),
                "subscription_acks": sum(m["subscription_acks"] for m in bitget_metrics),
                "connections": sum(m["connections"] for m in bitget_metrics),
                "reconnects": sum(m["reconnects"] for m in bitget_metrics),
                "pongs": sum(m["pongs"] for m in bitget_metrics),
                "integrity_failures": sum(m["integrity_failures"] for m in bitget_metrics),
                "symbol_subscription_errors": sum(m["symbol_subscription_errors"] for m in bitget_metrics),
                "terminal_shard_errors": shard_errors["bitget"],
                "retired_after_observation_window_shards": sum(
                    bool(m["retired_after_observation_window"]) for m in bitget_metrics
                ),
                "shards": [
                    {key: value for key, value in metrics.items() if key != "symbols_with_snapshot"}
                    | {"symbols_with_snapshot": len(metrics["symbols_with_snapshot"])}
                    for metrics in bitget_metrics
                ],
            },
            "mexc": {
                "symbols_with_snapshot": mexc_snapshots,
                "valid_books_at_end": mexc_valid,
                "fresh_books_at_end": mexc_fresh,
                "updates": sum(m["updates"] for m in mexc_metrics),
                "subscription_requests": sum(m["subscription_requests"] for m in mexc_metrics),
                "subscription_acks": sum(m["subscription_acks"] for m in mexc_metrics),
                "connections": sum(m["connections"] for m in mexc_metrics),
                "reconnects": sum(m["reconnects"] for m in mexc_metrics),
                "pongs": sum(m["pongs"] for m in mexc_metrics),
                "depth_commit_recoveries": sum(m["depth_commit_recoveries"] for m in mexc_metrics),
                "depth_commit_updates": sum(m["depth_commit_updates"] for m in mexc_metrics),
                "depth_commit_bridge_failures": sum(m["depth_commit_bridge_failures"] for m in mexc_metrics),
                "symbol_resnapshot_attempts": sum(m["symbol_resnapshot_attempts"] for m in mexc_metrics),
                "symbol_resnapshot_successes": sum(m["symbol_resnapshot_successes"] for m in mexc_metrics),
                "symbol_resnapshot_failures": sum(m["symbol_resnapshot_failures"] for m in mexc_metrics),
                "updates_covered_by_symbol_resnapshot": sum(m["updates_covered_by_symbol_resnapshot"] for m in mexc_metrics),
                "invalid_symbol_updates_suppressed": sum(m["invalid_symbol_updates_suppressed"] for m in mexc_metrics),
                "snapshot_failures": sum(m["snapshot_failures"] for m in mexc_metrics),
                "rate_limit_retries": sum(m["rate_limit_retries"] for m in mexc_metrics),
                "idle_channel_timeouts": sum(m["idle_channel_timeouts"] for m in mexc_metrics),
                "symbol_subscription_errors": sum(m["symbol_subscription_errors"] for m in mexc_metrics),
                "terminal_shard_errors": shard_errors["mexc"],
                "retired_after_observation_window_shards": sum(
                    bool(m["retired_after_observation_window"]) for m in mexc_metrics
                ),
                "shards": [
                    {key: value for key, value in metrics.items() if key != "symbols_with_snapshot"}
                    | {"symbols_with_snapshot": len(metrics["symbols_with_snapshot"])}
                    for metrics in mexc_metrics
                ],
            },
            "paired_observations": {
                "rows": observation_count,
                "quality_pass_rows": quality_pass_count,
                "quality_fail_rows": observation_count - quality_pass_count,
                "quality_pass_unique_symbols": len(quality_pass_symbols),
                "final_acceptance_rows": len(common),
                "final_acceptance_quality_pass_rows": final_quality_pass_rows,
                "final_acceptance_quality_fail_rows": len(common) - final_quality_pass_rows,
                "final_acceptance_quality_pass_unique_symbols": len(final_quality_pass_symbols),
                "final_acceptance_quality_failures_by_symbol": final_quality_failures,
                "final_acceptance_observed_at_ms": final_acceptance_at,
            },
            "ticker_crosscheck": ticker_check,
            "operational_gate": operational_gate,
            "operational_pass": all(operational_gate.values()),
            "restart_policy": (
                "Each scheduled run starts from new exchange-native snapshots. "
                "Checkpoints are audit evidence only and are never trusted to resume "
                "a sequence/version chain after process restart."
            ),
            "limitations": [
                "No trading, private endpoints, authenticated requests or transfers.",
                "GitHub Actions scheduled execution is periodic, not a permanently resident process.",
                f"Operational acceptance requires the full common universe to be considered and at least {MIN_OPERATIONAL_QUALITY_PAIRS} quality-passing pairs with valid depth on both venues. Missing, shallow, stale or otherwise poor-quality symbols are excluded individually; they do not invalidate unrelated eligible pairs. Healthy sequence-valid shards are closed cleanly at the observation deadline; only invalid shards remain active during the recovery grace. Momentary freshness is reported separately.",
                "A ticker comparison is diagnostic and has no arbitrary BBO discrepancy pass threshold.",
                "This capture pipeline does not establish convergence-strategy profitability.",
            ],
        }
        status_rows = []
        for item in common:
            b = bitget_books[item.bitget.symbol]
            m = mexc_books[item.mexc.symbol]
            final_row = final_status_by_base[item.base_asset]
            status_rows.append({
                "base_asset": item.base_asset,
                "bitget_symbol": item.bitget.symbol,
                "mexc_symbol": item.mexc.symbol,
                "bitget_valid": b.valid,
                "bitget_updates": b.applied_updates,
                "bitget_received_timestamp_ms": b.received_timestamp_ms,
                "bitget_age_ms_at_completion": (
                    completed_at - b.received_timestamp_ms
                    if b.received_timestamp_ms is not None else None
                ),
                "bitget_fresh_at_completion": (
                    b.valid and b.received_timestamp_ms is not None
                    and 0 <= completed_at - b.received_timestamp_ms <= SCREEN_MAX_AGE_MS
                ),
                "bitget_sequence": b.last_sequence,
                "bitget_reason": b.invalid_reason,
                "mexc_valid": m.valid,
                "mexc_updates": m.applied_updates,
                "mexc_received_timestamp_ms": m.received_timestamp_ms,
                "mexc_age_ms_at_completion": (
                    completed_at - m.received_timestamp_ms
                    if m.received_timestamp_ms is not None else None
                ),
                "mexc_fresh_at_completion": (
                    m.valid and m.received_timestamp_ms is not None
                    and 0 <= completed_at - m.received_timestamp_ms <= SCREEN_MAX_AGE_MS
                ),
                "mexc_version": m.last_version,
                "mexc_reason": m.invalid_reason,
                "final_pair_quality_pass": final_row["quality_pass"],
                "final_pair_quality_failures": final_row["quality_failures"],
                "final_source_timestamp_skew_ms": final_row["source_timestamp_skew_ms"],
            })
        _atomic_json(output_dir / "summary.json", summary)
        _atomic_json(output_dir / "per_symbol_status.json", status_rows)
        return summary
    finally:
        raw.close()
        if raw_frames is not None:
            raw_frames.close()
        paired.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("incremental-capture-output"))
    parser.add_argument("--duration-seconds", type=int, default=600)
    parser.add_argument("--max-symbols", type=int, default=0,
                        help="Diagnostic subset only; 0 means the complete common universe.")
    parser.add_argument("--shard-size", type=int, default=SHARD_SIZE)
    parser.add_argument("--max-reconnects", type=int, default=3)
    parser.add_argument("--recovery-grace-seconds", type=int, default=120)
    parser.add_argument(
        "--record-raw-frames",
        action="store_true",
        help="Persist every raw WebSocket frame; use for short diagnostic captures only.",
    )
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(run_capture(
            args.output_dir,
            duration_seconds=args.duration_seconds,
            max_symbols=args.max_symbols,
            shard_size=args.shard_size,
            max_reconnects=args.max_reconnects,
            record_raw_frames=args.record_raw_frames,
            recovery_grace_seconds=args.recovery_grace_seconds,
        ))
    except Exception as exc:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        _atomic_json(args.output_dir / "run_failed.json", {
            "failed_at_utc_ms": _now_ms(),
            "error_type": type(exc).__name__,
            "error": str(exc),
            "github_run_id": os.getenv("GITHUB_RUN_ID"),
            "github_sha": os.getenv("GITHUB_SHA"),
        })
        print(f"INCREMENTAL_CAPTURE_FAILED: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0 if summary["operational_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
