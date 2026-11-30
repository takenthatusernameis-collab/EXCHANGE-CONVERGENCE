from decimal import Decimal as D
import zlib

import pytest

from exchange_convergence.models import Exchange
from exchange_convergence.orderbook import (
    BookIntegrityError,
    DepthDelta,
    IncrementalOrderBook,
)


def bitget_checksum(bids, asks):
    parts = []
    for i in range(max(len(bids), len(asks))):
        if i < len(bids):
            parts.extend((str(bids[i][0]), str(bids[i][1])))
        if i < len(asks):
            parts.extend((str(asks[i][0]), str(asks[i][1])))
    value = zlib.crc32(":".join(parts).encode())
    return value if value < 2**31 else value - 2**32


def bitget_book():
    bids = [["100.00", "2.000"], ["99.00", "3.000"]]
    asks = [["101.00", "4.000"], ["102.00", "5.000"]]
    book = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    book.apply_snapshot(
        bids, asks, timestamp_ms=1000, received_timestamp_ms=1010,
        checksum=bitget_checksum(bids, asks),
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


def test_bitget_checksum_mismatch_invalidates_and_clears_state():
    book = IncrementalOrderBook(Exchange.BITGET, "BTCUSDT")
    with pytest.raises(BookIntegrityError, match="checksum_mismatch"):
        book.apply_snapshot(
            [["100", "2"]], [["101", "3"]],
            timestamp_ms=1000, received_timestamp_ms=1010, checksum=123,
        )
    assert not book.valid
    assert not book.bids
    with pytest.raises(BookIntegrityError, match="checksum"):
        book.to_order_book()


def test_bitget_delta_replaces_quantity_and_zero_deletes_level():
    book = bitget_book()
    bids = [["100.00", "7.000"], ["99.00", "0"]]
    asks = [["101.00", "4.000"]]
    checksum = bitget_checksum(
        [["100.00", "7.000"]], [["101.00", "4.000"], ["102.00", "5.000"]]
    )
    book.apply_delta(DepthDelta(
        bids=tuple(map(tuple, bids)), asks=tuple(map(tuple, asks)),
        timestamp_ms=1100, received_timestamp_ms=1110, checksum=checksum,
    ))
    assert book.bids[D("100.00")].quantity == D("7.000")
    assert D("99.00") not in book.bids
    assert book.applied_updates == 1


def test_bitget_missing_checksum_fails_closed():
    book = bitget_book()
    with pytest.raises(BookIntegrityError, match="missing_bitget_checksum"):
        book.apply_delta(DepthDelta(
            bids=(("100", "2"),), asks=(),
            timestamp_ms=1100, received_timestamp_ms=1110,
        ))
    assert not book.valid
    assert not book.bids


def test_mexc_version_must_be_exactly_contiguous():
    book = mexc_book()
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
