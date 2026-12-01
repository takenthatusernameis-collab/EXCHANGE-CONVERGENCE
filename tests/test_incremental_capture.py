from __future__ import annotations

import asyncio
import gzip
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from exchange_convergence.depth_protocols import BookFrame
from exchange_convergence.incremental_capture import (
    JsonlGzipLog,
    _buffer_mexc_frame_until_snapshot,
    _book_flags,
    _checkpoint,
    _chunks,
    run_capture,
    _snapshot_covers_mexc_update,
    _is_mexc_idle_channel_timeout,
    _recover_mexc_symbol_from_snapshot,
    _operational_gate,
    _run_bounded_initializations,
    _record_raw_frame,
    _shard_ready_for_recovery_retirement,
)
from exchange_convergence.models import Exchange
from exchange_convergence.orderbook import IncrementalOrderBook
from exchange_convergence.stream_capture import ClockCalibration


def _valid_books(now: int):
    bitget = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    bitget.apply_snapshot(
        [["100", "2"]], [["101", "3"]],
        timestamp_ms=now, received_timestamp_ms=now,
        seq=100, pseq=99,
    )
    mexc = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
    mexc.apply_snapshot(
        [["100", "2"]], [["101", "3"]],
        timestamp_ms=now - 100, received_timestamp_ms=now,
        version=200,
    )
    return bitget, mexc



def test_raw_wire_frames_are_persisted_only_when_explicitly_enabled():
    class Writer:
        def __init__(self):
            self.rows = []

        def write(self, row):
            self.rows.append(row)

    row = {"exchange": "bitget", "raw_message": "frame"}
    _record_raw_frame(None, row)

    enabled_writer = Writer()
    _record_raw_frame(enabled_writer, row)
    assert enabled_writer.rows == [row]



def test_shard_retires_only_after_observation_window_when_all_books_are_valid():
    books = {
        "BTC_USDT": SimpleNamespace(valid=True),
        "ETH_USDT": SimpleNamespace(valid=True),
    }
    symbols = ["BTC_USDT", "ETH_USDT"]

    assert not _shard_ready_for_recovery_retirement(
        symbols, books, now=99.0, observation_deadline=100.0
    )
    books["ETH_USDT"].valid = False
    assert not _shard_ready_for_recovery_retirement(
        symbols, books, now=101.0, observation_deadline=100.0
    )
    books["ETH_USDT"].valid = True
    assert _shard_ready_for_recovery_retirement(
        symbols, books, now=101.0, observation_deadline=100.0
    )
    class CompletedTask:
        @staticmethod
        def done():
            return True

    failed_task = CompletedTask()
    assert not _shard_ready_for_recovery_retirement(
        symbols, books, now=101.0, observation_deadline=100.0,
        health_tasks=(failed_task,),
    )
    assert not _shard_ready_for_recovery_retirement(
        [], books, now=101.0, observation_deadline=100.0
    )


def test_chunks_preserve_all_items_and_bound_each_shard():
    items = [SimpleNamespace(i=i) for i in range(101)]
    chunks = _chunks(items, 40)
    assert [len(chunk) for chunk in chunks] == [40, 40, 21]
    assert [item.i for chunk in chunks for item in chunk] == list(range(101))



def test_bounded_initializations_use_all_workers_without_exceeding_limit():
    async def scenario():
        symbols = [f"SYMBOL-{index}" for index in range(24)]
        active = 0
        peak = 0
        completed = []

        async def initialize(symbol):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            completed.append(symbol)
            active -= 1

        await _run_bounded_initializations(
            symbols, initialize, concurrency=6
        )
        assert len(completed) == len(symbols)
        assert set(completed) == set(symbols)
        assert peak == 6

    asyncio.run(scenario())

def test_paired_book_quality_passes_with_fresh_aligned_books():
    now = 1_800_000_000_000
    bitget, mexc = _valid_books(now)
    row, passed = _book_flags(bitget, mexc, now)
    assert passed
    assert row["quality_pass"] is True
    assert row["source_timestamp_skew_ms"] == 100
    assert row["bitget"]["best_bid"] == "100"
    assert row["mexc"]["best_ask"] == "101"


def test_paired_book_quality_flags_missing_and_stale_books():
    now = 1_800_000_000_000
    bitget, _ = _valid_books(now - 200_000)
    row, passed = _book_flags(bitget, None, now)
    assert not passed
    assert "mexc_book_unavailable" in row["quality_failures"]
    assert "bitget_book_age_out_of_range" in row["quality_failures"]


def test_checkpoint_is_gzip_json_and_contains_restart_policy(tmp_path):
    now = 1_800_000_000_000
    bitget, mexc = _valid_books(now)
    _checkpoint(tmp_path, {"BTCUSDT": bitget, "BTC_USDT": mexc}, now)
    files = list((tmp_path / "checkpoints").glob("*.json.gz"))
    assert len(files) == 1
    with gzip.open(files[0], "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    assert payload["schema_version"] == 1
    assert payload["restart_policy"] == "cold_reinitialize_from_exchange_snapshot"
    assert {row["symbol"] for row in payload["books"]} == {"BTCUSDT", "BTC_USDT"}
    manifest_lines = (tmp_path / "checkpoints" / "manifest.jsonl").read_text().splitlines()
    assert len(manifest_lines) == 1
    manifest = json.loads(manifest_lines[0])
    assert manifest["file"] == files[0].name
    assert len(manifest["sha256"]) == 64


def test_gzip_event_log_is_readable_jsonl(tmp_path):
    path = tmp_path / "events.jsonl.gz"
    log = JsonlGzipLog(path)
    log.write({"event": "snapshot", "version": 10})
    log.close()
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        row = json.loads(handle.readline())
    assert row == {"event": "snapshot", "version": 10}


def test_capture_rejects_out_of_bounds_duration_before_network(tmp_path):
    with pytest.raises(ValueError, match="duration_seconds"):
        asyncio.run(run_capture(tmp_path, duration_seconds=30))



def test_pair_skew_uses_venue_clock_calibration_offsets():
    now = 1_800_000_000_000
    bitget, mexc = _valid_books(now)
    bitget_clock = ClockCalibration(
        exchange=Exchange.BITGET,
        server_time_ms=now - 5_000,
        local_before_ms=now,
        local_after_ms=now,
    )
    mexc_clock = ClockCalibration(
        exchange=Exchange.MEXC,
        server_time_ms=now - 100,
        local_before_ms=now,
        local_after_ms=now,
    )
    row, passed = _book_flags(
        bitget, mexc, now,
        bitget_clock=bitget_clock,
        mexc_clock=mexc_clock,
    )
    assert passed
    assert row["source_timestamp_skew_ms"] == 5_000
    assert row["clock_calibration_uncertainty_ms"] == 0



def test_mexc_rest_snapshot_covers_delayed_websocket_versions():
    assert _snapshot_covers_mexc_update(100, 100)
    assert _snapshot_covers_mexc_update(99, 100)
    assert not _snapshot_covers_mexc_update(101, 100)


def test_mexc_idle_channel_notice_is_classified_without_disconnecting_shard():
    assert _is_mexc_idle_channel_timeout(
        "more than 60 seconds no response, close the channel"
    )
    assert not _is_mexc_idle_channel_timeout("Contract doesn't exist!")



def test_mexc_deltas_are_buffered_until_their_symbol_snapshot_is_ready():
    frame = BookFrame(
        exchange=Exchange.MEXC,
        symbol="BTC_USDT",
        action="update",
        bids=(("100", "1"),),
        asks=(),
        timestamp_ms=1_800_000_000_000,
        received_timestamp_ms=1_800_000_000_001,
        version=201,
    )
    snapshots = {}
    pending = {}
    assert not _buffer_mexc_frame_until_snapshot(frame, snapshots, pending)
    assert pending == {"BTC_USDT": [frame]}
    snapshots["BTC_USDT"] = 200
    assert _buffer_mexc_frame_until_snapshot(frame, snapshots, pending)
    assert pending == {"BTC_USDT": [frame]}


def _mexc_snapshot_payload(version, bid="100", ask="101"):
    return {
        "success": True,
        "code": 0,
        "data": {
            "symbol": "BTC_USDT",
            "bids": [[bid, "2", 1]],
            "asks": [[ask, "3", 1]],
            "version": version,
            "timestamp": 1_800_000_000_000 + version,
        },
    }


def _mexc_update(version, bid="100", begin_version=None):
    return BookFrame(
        exchange=Exchange.MEXC,
        symbol="BTC_USDT",
        action="update",
        bids=((bid, "4"),),
        asks=(),
        timestamp_ms=1_800_000_000_000 + version,
        received_timestamp_ms=1_800_000_000_001 + version,
        version=version,
        begin_version=begin_version,
    )


def test_symbol_resnapshot_covers_a_triggering_frame_already_in_snapshot():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        snapshot_versions = {"BTC_USDT": 10}
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []
        async def fetch(path):
            assert path == "/api/v1/contract/depth/BTC_USDT"
            return _mexc_snapshot_payload(20, bid="100", ask="101")

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT", book=book, triggering_frame=_mexc_update(18),
            snapshot_versions=snapshot_versions, fetch_json=fetch,
            metrics=metrics, record=records.append, shard_id=0,
        )
        assert recovered
        assert book.valid and book.last_version == 20
        assert snapshot_versions["BTC_USDT"] == 20
        assert book.to_order_book().best_bid == Decimal("100")
        assert metrics["updates_covered_by_symbol_resnapshot"] == 1
        assert metrics["symbol_resnapshot_successes"] == 1
    asyncio.run(scenario())


def test_symbol_resnapshot_applies_the_next_contiguous_websocket_frame():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []
        async def fetch(path):
            return _mexc_snapshot_payload(30)

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT", book=book, triggering_frame=_mexc_update(31, bid="100"),
            snapshot_versions={"BTC_USDT": 10}, fetch_json=fetch,
            metrics=metrics, record=records.append, shard_id=1,
        )
        assert recovered
        assert book.last_version == 31
        assert book.bids[Decimal("100")].quantity == Decimal("4")
        assert metrics["updates"] == 1
    asyncio.run(scenario())


def test_symbol_resnapshot_uses_exact_depth_commit_bridge_before_trigger():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []
        async def fetch(path):
            if path == "/api/v1/contract/depth/BTC_USDT":
                return _mexc_snapshot_payload(10)
            assert path == "/api/v1/contract/depth_commits/BTC_USDT/1000"
            return {
                "success": True, "code": 0,
                "data": [
                    {"version": 11, "bids": [["99", "2"]], "asks": []},
                    {"version": 12, "bids": [["100", "3"]], "asks": []},
                ],
            }

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT", book=book, triggering_frame=_mexc_update(13, bid="100"),
            snapshot_versions={"BTC_USDT": 10}, fetch_json=fetch,
            metrics=metrics, record=records.append, shard_id=2,
        )
        assert recovered
        assert book.last_version == 13
        assert metrics["depth_commit_updates"] == 2
        assert metrics["depth_commit_recoveries"] == 1
        assert metrics["updates"] == 1
    asyncio.run(scenario())


def test_symbol_resnapshot_bridges_to_depth_merge_begin_then_applies_end_range():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []

        async def fetch(path):
            if path == "/api/v1/contract/depth/BTC_USDT":
                return _mexc_snapshot_payload(10)
            assert path == "/api/v1/contract/depth_commits/BTC_USDT/1000"
            return {
                "success": True, "code": 0,
                "data": [{"version": 11, "bids": [["99", "2"]], "asks": []}],
            }

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT",
            book=book,
            triggering_frame=_mexc_update(14, bid="100", begin_version=12),
            snapshot_versions={"BTC_USDT": 10},
            fetch_json=fetch,
            metrics=metrics,
            record=records.append,
            shard_id=3,
        )
        assert recovered
        assert book.last_version == 14
        assert metrics["depth_commit_updates"] == 1
        assert metrics["depth_commit_recoveries"] == 1
        assert metrics["updates"] == 1

    asyncio.run(scenario())


def test_symbol_resnapshot_retries_when_depth_commits_do_not_bridge():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []
        snapshot_calls = 0
        async def fetch(path):
            nonlocal snapshot_calls
            if path == "/api/v1/contract/depth/BTC_USDT":
                snapshot_calls += 1
                return _mexc_snapshot_payload(10 if snapshot_calls == 1 else 13)
            return {"success": True, "code": 0, "data": []}

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT", book=book, triggering_frame=_mexc_update(13),
            snapshot_versions={"BTC_USDT": 10}, fetch_json=fetch,
            metrics=metrics, record=records.append, shard_id=3,
        )
        assert recovered
        assert snapshot_calls == 2
        assert book.last_version == 13
        assert metrics["symbol_resnapshot_attempts"] == 2
        assert metrics["symbol_resnapshot_successes"] == 1
        assert metrics.get("symbol_resnapshot_failures", 0) == 0
    asyncio.run(scenario())


def test_symbol_resnapshot_failure_quarantines_only_the_book():
    async def scenario():
        book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
        book.apply_snapshot(
            [["99", "2"]], [["102", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, version=10,
        )
        metrics = {"depth_commit_updates": 0, "depth_commit_recoveries": 0, "updates": 0}
        records = []
        async def fetch(path):
            if path == "/api/v1/contract/depth/BTC_USDT":
                return _mexc_snapshot_payload(10)
            return {"success": True, "code": 0, "data": []}

        recovered = await _recover_mexc_symbol_from_snapshot(
            symbol="BTC_USDT", book=book, triggering_frame=_mexc_update(13),
            snapshot_versions={"BTC_USDT": 10}, fetch_json=fetch,
            metrics=metrics, record=records.append, shard_id=4, max_attempts=2,
        )
        assert not recovered
        assert not book.valid
        assert metrics["symbol_resnapshot_failures"] == 1
        assert any(row["event"] == "symbol_quarantined_after_resnapshot_failure" for row in records)
    asyncio.run(scenario())



def test_operational_gate_requires_complete_universe_and_minimum_eligible_pairs():
    gate = _operational_gate(
        full_count=511,
        selected_count=511,
        bitget_snapshots=506,
        mexc_snapshots=506,
        bitget_valid=506,
        mexc_valid=506,
        quality_pass_unique_symbols=506,
        terminal_shard_errors={"bitget": ["one quarantined shard"], "mexc": []},
    )
    assert all(gate.values())


def test_operational_gate_allows_quiet_but_sequence_valid_books_when_pair_passed():
    # End-of-run freshness is a separate diagnostic. A quiet unchanged order
    # book can remain sequence-valid without a new delta receipt in 120 seconds.
    gate = _operational_gate(
        full_count=511,
        selected_count=511,
        bitget_snapshots=511,
        mexc_snapshots=511,
        bitget_valid=511,
        mexc_valid=511,
        quality_pass_unique_symbols=511,
        terminal_shard_errors={"bitget": [], "mexc": []},
    )
    assert all(gate.values())


def test_operational_gate_fails_only_when_eligible_coverage_is_insufficient():
    base = {
        "full_count": 511,
        "selected_count": 511,
        "bitget_snapshots": 511,
        "mexc_snapshots": 511,
        "bitget_valid": 511,
        "mexc_valid": 511,
        "quality_pass_unique_symbols": 511,
        "terminal_shard_errors": {"bitget": [], "mexc": []},
    }
    scenarios = [
        {"selected_count": 510},
        {"bitget_snapshots": 19},
        {"mexc_snapshots": 19},
        {"bitget_valid": 19},
        {"mexc_valid": 19},
        {"quality_pass_unique_symbols": 19},
    ]
    for override in scenarios:
        gate = _operational_gate(**(base | override))
        assert not all(gate.values())


def test_operational_gate_does_not_fail_for_excluded_symbols_or_one_shard_error():
    gate = _operational_gate(
        full_count=511,
        selected_count=511,
        bitget_snapshots=500,
        mexc_snapshots=498,
        bitget_valid=500,
        mexc_valid=498,
        quality_pass_unique_symbols=480,
        terminal_shard_errors={"bitget": ["shard-3 closed"], "mexc": ["shard-7 closed"]},
    )
    assert all(gate.values())


def test_capture_rejects_recovery_grace_above_bounded_maximum(tmp_path):
    with pytest.raises(ValueError, match="recovery_grace_seconds"):
        asyncio.run(run_capture(tmp_path, duration_seconds=60, recovery_grace_seconds=301))
