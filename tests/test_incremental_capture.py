from __future__ import annotations

import asyncio
import gzip
import json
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


def test_chunks_preserve_all_items_and_bound_each_shard():
    items = [SimpleNamespace(i=i) for i in range(101)]
    chunks = _chunks(items, 40)
    assert [len(chunk) for chunk in chunks] == [40, 40, 21]
    assert [item.i for chunk in chunks for item in chunk] == list(range(101))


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
