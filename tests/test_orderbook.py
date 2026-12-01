from decimal import Decimal as D

import pytest

from exchange_convergence.models import Exchange
from exchange_convergence.orderbook import (
    BookIntegrityError,
    DepthDelta,
    IncrementalOrderBook,
)


def bitget_book():
    bids = [["100.00", "2.000"], ["99.00", "3.000"]]
    asks = [["101.00", "4.000"], ["102.00", "5.000"]]
    book = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    book.apply_snapshot(
        bids, asks, timestamp_ms=1000, received_timestamp_ms=1010,
        seq=100, pseq=90,
    )
    return book


def mexc_book():
    book = IncrementalOrderBook(
        Exchange.MEXC, "BTC_USDT", contract_size_base=D("0.001")
    )
    book.apply_snapshot(
        [["100", "10"], ["99", "20"]],
        [["101", "30"], ["102", "40"]],
        timestamp_ms=1000, received_timestamp_ms=1010, version=50,
    )
    return book


def test_bitget_snapshot_preserves_raw_decimal_text_and_publishes_sorted_book():
    book = bitget_book()
    assert book.valid
    assert book.bids[D("100.00")].quantity_text == "2.000"
    normalized = book.to_order_book()
    assert normalized.best_bid == D("100.00")
    assert normalized.best_ask == D("101.00")
    assert normalized.bids[0].quantity_base == D("2.000")


def test_bitget_first_update_must_bridge_snapshot_sequence_range():
    book = bitget_book()
    book.apply_delta(DepthDelta(
        bids=(("100.00", "7.000"), ("99.00", "0")),
        asks=(("101.00", "4.000"),),
        timestamp_ms=1100, received_timestamp_ms=1110, seq=101, pseq=95,
    ))
    assert book.last_sequence == 101
    assert not book.awaiting_first_bitget_update
    assert book.bids[D("100.00")].quantity == D("7.000")
    assert D("99.00") not in book.bids


def test_bitget_first_update_outside_snapshot_sequence_range_invalidates():
    book = bitget_book()
    with pytest.raises(BookIntegrityError, match="does_not_bridge_snapshot"):
        book.apply_delta(DepthDelta(
            bids=(), asks=(), timestamp_ms=1100, received_timestamp_ms=1110,
            seq=105, pseq=101,
        ))
    assert not book.valid
    assert not book.bids


def test_bitget_subsequent_updates_require_exact_pseq_continuity():
    book = bitget_book()
    book.apply_delta(DepthDelta(
        bids=(), asks=(), timestamp_ms=1100, received_timestamp_ms=1110,
        seq=101, pseq=100,
    ))
    book.apply_delta(DepthDelta(
        bids=(("100.00", "8.000"),), asks=(),
        timestamp_ms=1200, received_timestamp_ms=1210, seq=102, pseq=101,
    ))
    assert book.last_sequence == 102
    with pytest.raises(BookIntegrityError, match="sequence_gap"):
        book.apply_delta(DepthDelta(
            bids=(), asks=(), timestamp_ms=1300, received_timestamp_ms=1310,
            seq=104, pseq=101,
        ))
    assert not book.valid
    assert not book.asks


def test_bitget_missing_sequence_fields_fail_closed():
    book = bitget_book()
    with pytest.raises(BookIntegrityError, match="missing_or_invalid_bitget_sequence"):
        book.apply_delta(DepthDelta(
            bids=(), asks=(), timestamp_ms=1100, received_timestamp_ms=1110,
        ))
    assert not book.valid


def test_mexc_version_must_be_exactly_contiguous():
    book = mexc_book()
    assert book.valid is False
    assert book.last_version is None
    with pytest.raises(BookIntegrityError, match="version_gap"):
        book.apply_delta(DepthDelta(
            bids=(("100", "11"),), asks=(),
            timestamp_ms=1100, received_timestamp_ms=1110, version=52,
        ))
    assert not book.valid
    assert book.last_version is None
    assert not book.asks


def test_mexc_delta_replaces_contract_quantity_and_zero_deletes():
    book = mexc_book()
    book.apply_delta(DepthDelta(
        bids=(("100", "15"), ("99", "0")),
        asks=(("101", "0"), ("103", "25")),
        timestamp_ms=1100, received_timestamp_ms=1110, version=51,
    ))
    normalized = book.to_order_book()
    assert book.last_version == 51
    assert normalized.bids[0].quantity_base == D("0.015")
    assert D("99") not in book.bids
    assert D("101") not in book.asks
    assert normalized.asks[0].price == D("102")


def test_snapshot_recovery_replaces_prior_state_after_invalidation():
    book = mexc_book()
    with pytest.raises(BookIntegrityError):
        book.apply_delta(DepthDelta(
            bids=(), asks=(), timestamp_ms=1100, received_timestamp_ms=1110,
            version=53,
        ))
    book.apply_snapshot(
        [["90", "2"]], [["91", "3"]],
        timestamp_ms=1200, received_timestamp_ms=1210, version=80,
    )
    assert book.valid
    assert book.recovery_count == 2
    assert book.last_version == 80
    assert D("100") not in book.bids
    assert book.to_order_book().best_bid == D("90")


@pytest.mark.parametrize(
    "bids,asks",
    [
        ([["101", "1"]], [["101", "2"]]),
        ([["100", "-1"]], [["101", "2"]]),
        ([["100", "1"], ["100", "2"]], [["101", "2"]]),
        ([["NaN", "1"]], [["101", "2"]]),
    ],
)
def test_invalid_snapshot_is_rejected_and_cleared(bids, asks):
    book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
    with pytest.raises(BookIntegrityError):
        book.apply_snapshot(
            bids, asks, timestamp_ms=1000, received_timestamp_ms=1010, version=1
        )
    assert not book.valid
    assert not book.bids
    assert not book.asks


def test_mexc_snapshot_requires_version():
    book = IncrementalOrderBook(Exchange.MEXC, "BTC_USDT")
    with pytest.raises(BookIntegrityError, match="snapshot_version"):
        book.apply_snapshot(
            [["100", "1"]], [["101", "1"]],
            timestamp_ms=1000, received_timestamp_ms=1010,
        )
    assert not book.valid


def test_bitget_snapshot_requires_sequence_metadata():
    book = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    with pytest.raises(BookIntegrityError, match="snapshot_sequence"):
        book.apply_snapshot(
            [["100", "1"]], [["101", "1"]],
            timestamp_ms=1000, received_timestamp_ms=1010,
        )
    assert not book.valid



def test_cached_best_prices_update_and_recompute_after_deletion():
    book = mexc_book()
    assert book.best_bid_price == D("100")
    assert book.best_ask_price == D("101")
    book.apply_delta(DepthDelta(
        bids=(("100.5", "5"),),
        asks=(("101.5", "6"),),
        timestamp_ms=1100, received_timestamp_ms=1110, version=51,
    ))
    assert book.best_bid_price == D("100.5")
    assert book.best_ask_price == D("101")
    book.apply_delta(DepthDelta(
        bids=(("100.5", "0"),),
        asks=(("101", "0"),),
        timestamp_ms=1200, received_timestamp_ms=1210, version=52,
    ))
    assert book.best_bid_price == D("100")
    assert book.best_ask_price == D("101.5")


def test_book_trims_only_when_level_cap_is_exceeded_and_keeps_best():
    book = IncrementalOrderBook(
        Exchange.MEXC, "BTC_USDT", max_levels_per_side=3
    )
    book.apply_snapshot(
        [["100", "1"], ["99", "1"], ["98", "1"]],
        [["101", "1"], ["102", "1"], ["103", "1"]],
        timestamp_ms=1000, received_timestamp_ms=1010, version=10,
    )
    book.apply_delta(DepthDelta(
        bids=(("97", "1"),), asks=(("104", "1"),),
        timestamp_ms=1100, received_timestamp_ms=1110, version=11,
    ))
    assert set(book.bids) == {D("100"), D("99"), D("98")}
    assert set(book.asks) == {D("101"), D("102"), D("103")}
    assert book.best_bid_price == D("100")
    assert book.best_ask_price == D("101")



def test_mexc_depth_merge_accepts_a_version_range_that_covers_next_missing_version():
    book = mexc_book()
    book.apply_delta(DepthDelta(
        bids=(("100", "4"),),
        asks=(),
        timestamp_ms=1100,
        received_timestamp_ms=1110,
        version=52,
        begin_version=49,
    ))
    assert book.last_version == 52
    assert book.bids[D("100")].quantity == D("4")
    assert book.to_order_book().bids[0].quantity_base == D("0.004")


def test_mexc_depth_merge_rejects_a_range_that_starts_after_next_missing_version():
    book = mexc_book()
    with pytest.raises(BookIntegrityError, match="version_gap"):
        book.apply_delta(DepthDelta(
            bids=(("100", "4"),),
            asks=(),
            timestamp_ms=1100,
            received_timestamp_ms=1110,
            version=53,
            begin_version=52,
        ))
    assert not book.valid
    assert book.last_version is None
