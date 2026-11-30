"""Strict parsers for current Bitget UTA v3 and MEXC incremental depth feeds."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .models import Exchange
from .orderbook import DepthDelta, IncrementalOrderBook


class BookProtocolError(ValueError):
    """Raised when an exchange frame does not match the documented protocol."""


@dataclass(frozen=True, slots=True)
class BookFrame:
    exchange: Exchange
    symbol: str
    action: str
    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]
    timestamp_ms: int
    received_timestamp_ms: int
    version: int | None = None
    seq: int | None = None
    pseq: int | None = None

    def apply_to(self, book: IncrementalOrderBook) -> None:
        if book.exchange is not self.exchange or book.symbol != self.symbol:
            raise BookProtocolError("frame_book_identity_mismatch")
        if self.action == "snapshot":
            book.apply_snapshot(
                self.bids,
                self.asks,
                timestamp_ms=self.timestamp_ms,
                received_timestamp_ms=self.received_timestamp_ms,
                version=self.version,
                seq=self.seq,
                pseq=self.pseq,
            )
        elif self.action == "update":
            book.apply_delta(DepthDelta(
                bids=self.bids,
                asks=self.asks,
                timestamp_ms=self.timestamp_ms,
                received_timestamp_ms=self.received_timestamp_ms,
                version=self.version,
                seq=self.seq,
                pseq=self.pseq,
            ))
        else:
            raise BookProtocolError(f"unsupported_book_action:{self.action}")


def _json_object(message: str | bytes) -> dict[str, Any]:
    try:
        text = message.decode("utf-8") if isinstance(message, bytes) else message
        payload = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BookProtocolError("invalid_json_frame") from exc
    if not isinstance(payload, dict):
        raise BookProtocolError("frame_must_be_json_object")
    return payload


def _levels(value: Any, *, side: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise BookProtocolError(f"{side}_must_be_array")
    result: list[tuple[str, str]] = []
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise BookProtocolError(f"malformed_{side}_level")
        # Keep the source representation intact for the raw event/audit path.
        result.append((str(row[0]), str(row[1])))
    return tuple(result)


def _positive_int(value: Any, *, field: str, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise BookProtocolError(f"invalid_{field}")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise BookProtocolError(f"invalid_{field}") from exc
    if result < 0 or (result == 0 and not allow_zero):
        raise BookProtocolError(f"invalid_{field}")
    return result


def parse_bitget_uta_books(
    message: str | bytes,
    *,
    expected_symbol: str | None,
    received_timestamp_ms: int,
) -> BookFrame | None:
    """Parse UTA v3 topic=books JSON; never accept Classic v2 frames here."""
    payload = _json_object(message)
    event = payload.get("event")
    if event == "subscribe":
        return None
    if event == "error":
        raise BookProtocolError(
            f"bitget_subscription_error:{payload.get('code')}:{payload.get('msg')}"
        )
    arg = payload.get("arg")
    if not isinstance(arg, dict):
        raise BookProtocolError("bitget_missing_arg")
    if str(arg.get("instType", "")).lower() != "usdt-futures":
        raise BookProtocolError("bitget_wrong_instrument_type")
    if arg.get("topic") != "books":
        raise BookProtocolError("bitget_wrong_topic_or_classic_schema")
    symbol = str(arg.get("symbol", ""))
    if not symbol or (expected_symbol is not None and symbol != expected_symbol):
        raise BookProtocolError("bitget_unexpected_symbol")
    action = payload.get("action")
    if action not in {"snapshot", "update"}:
        raise BookProtocolError("bitget_invalid_book_action")
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise BookProtocolError("bitget_expected_single_book_payload")
    row = data[0]
    timestamp = row.get("ts") or payload.get("ts")
    if timestamp is None:
        raise BookProtocolError("bitget_missing_timestamp")
    seq = _positive_int(row.get("seq"), field="seq", allow_zero=True)
    pseq = _positive_int(row.get("pseq"), field="pseq", allow_zero=True)
    return BookFrame(
        exchange=Exchange.BITGET,
        symbol=symbol,
        action=action,
        bids=_levels(row.get("b"), side="bids"),
        asks=_levels(row.get("a"), side="asks"),
        timestamp_ms=_positive_int(timestamp, field="timestamp"),
        received_timestamp_ms=_positive_int(
            received_timestamp_ms, field="received_timestamp"
        ),
        seq=seq,
        pseq=pseq,
    )


def parse_mexc_depth_update(
    message: str | bytes,
    *,
    expected_symbol: str | None,
    received_timestamp_ms: int,
) -> BookFrame | None:
    """Parse MEXC push.depth; full-depth snapshots are not accepted as deltas."""
    payload = _json_object(message)
    channel = payload.get("channel")
    if channel == "pong":
        return None
    if channel in {"rs.sub.depth", "rs.unsub.depth"} or str(channel).startswith(("rs.sub.depth.", "rs.unsub.depth.")):
        if payload.get("data") != "success":
            raise BookProtocolError("mexc_subscription_ack_not_success")
        return None
    if channel == "rs.error":
        raise BookProtocolError(f"mexc_subscription_error:{payload.get('data')}")
    if channel != "push.depth":
        raise BookProtocolError("mexc_wrong_channel_or_full_snapshot_schema")
    symbol = str(payload.get("symbol", ""))
    if not symbol or (expected_symbol is not None and symbol != expected_symbol):
        raise BookProtocolError("mexc_unexpected_symbol")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise BookProtocolError("mexc_missing_depth_data")
    timestamp = data.get("cts") or data.get("timestamp") or payload.get("ts")
    if timestamp is None:
        raise BookProtocolError("mexc_missing_timestamp")
    version = _positive_int(data.get("version"), field="version", allow_zero=True)
    return BookFrame(
        exchange=Exchange.MEXC,
        symbol=symbol,
        action="update",
        bids=_levels(data.get("bids"), side="bids"),
        asks=_levels(data.get("asks"), side="asks"),
        timestamp_ms=_positive_int(timestamp, field="timestamp"),
        received_timestamp_ms=_positive_int(
            received_timestamp_ms, field="received_timestamp"
        ),
        version=version,
    )


def parse_mexc_rest_depth_snapshot(
    payload: Any,
    *,
    expected_symbol: str,
    received_timestamp_ms: int,
) -> BookFrame:
    """Parse MEXC REST depth response into the versioned snapshot frame."""
    if not isinstance(payload, dict):
        raise BookProtocolError("mexc_rest_snapshot_must_be_object")
    if payload.get("success") is False:
        raise BookProtocolError(f"mexc_rest_snapshot_error:{payload.get('code')}")
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise BookProtocolError("mexc_rest_snapshot_missing_data")
    symbol = str(data.get("symbol", expected_symbol))
    if symbol != expected_symbol:
        raise BookProtocolError("mexc_rest_snapshot_unexpected_symbol")
    timestamp = data.get("timestamp")
    version = _positive_int(data.get("version"), field="snapshot_version", allow_zero=True)
    if timestamp is None:
        raise BookProtocolError("mexc_rest_snapshot_missing_timestamp")
    return BookFrame(
        exchange=Exchange.MEXC,
        symbol=symbol,
        action="snapshot",
        bids=_levels(data.get("bids"), side="bids"),
        asks=_levels(data.get("asks"), side="asks"),
        timestamp_ms=_positive_int(timestamp, field="timestamp"),
        received_timestamp_ms=_positive_int(
            received_timestamp_ms, field="received_timestamp"
        ),
        version=version,
    )


def parse_mexc_depth_commits(
    payload: Any,
    *,
    expected_symbol: str,
    timestamp_ms: int,
    received_timestamp_ms: int,
) -> tuple[BookFrame, ...]:
    """Parse recent MEXC versioned depth commits for explicit gap recovery."""
    if not isinstance(payload, dict):
        raise BookProtocolError("mexc_depth_commits_must_be_object")
    if payload.get("success") is False:
        raise BookProtocolError(f"mexc_depth_commits_error:{payload.get('code')}")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise BookProtocolError("mexc_depth_commits_data_must_be_array")
    frames: list[BookFrame] = []
    for row in rows:
        if not isinstance(row, dict):
            raise BookProtocolError("mexc_depth_commit_must_be_object")
        symbol = str(row.get("symbol", expected_symbol))
        if symbol != expected_symbol:
            raise BookProtocolError("mexc_depth_commit_unexpected_symbol")
        frames.append(BookFrame(
            exchange=Exchange.MEXC,
            symbol=symbol,
            action="update",
            bids=_levels(row.get("bids"), side="bids"),
            asks=_levels(row.get("asks"), side="asks"),
            timestamp_ms=_positive_int(timestamp_ms, field="timestamp"),
            received_timestamp_ms=_positive_int(
                received_timestamp_ms, field="received_timestamp"
            ),
            version=_positive_int(
                row.get("version"), field="commit_version", allow_zero=True
            ),
        ))
    frames.sort(key=lambda frame: frame.version if frame.version is not None else -1)
    versions = [frame.version for frame in frames]
    if len(versions) != len(set(versions)):
        raise BookProtocolError("duplicate_mexc_depth_commit_version")
    return tuple(frames)


def select_mexc_commit_bridge(
    commits: tuple[BookFrame, ...],
    *,
    current_version: int,
    observed_version: int,
) -> tuple[BookFrame, ...]:
    """Return only a complete contiguous chain from current to observed-1."""
    if current_version < 0 or observed_version <= current_version:
        raise BookProtocolError("invalid_mexc_commit_bridge_bounds")
    expected = list(range(current_version + 1, observed_version))
    by_version = {frame.version: frame for frame in commits}
    missing = [version for version in expected if version not in by_version]
    if missing:
        available = sorted(
            version for version in by_version
            if version is not None and current_version < version < observed_version
        )
        raise BookProtocolError(
            f"mexc_depth_commits_do_not_bridge_gap:missing={missing}:available={available}"
        )
    return tuple(by_version[version] for version in expected)
