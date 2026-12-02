"""Read-only public REST adapters for Bitget USDT-M and MEXC USDT contracts.

All quantities are normalized into base-asset units before entering OrderBook.
The adapters deliberately expose no authenticated or order-management methods.
"""

from __future__ import annotations

import json
import time
import threading
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from .models import (
    BookLevel,
    ContractSpec,
    Exchange,
    OrderBook,
    QuantityUnit,
    ZERO,
    as_decimal,
)


class PublicApiError(RuntimeError):
    """An HTTP, transport, or exchange-level public API error."""


class PublicRestClient:
    """Small standard-library HTTPS client with retry and per-venue pacing."""

    def __init__(
        self,
        *,
        base_url: str,
        user_agent: str = "exchange-convergence-research/0.1",
        timeout_seconds: float = 15.0,
        min_request_interval_seconds: float = 0.1,
        max_retries: int = 3,
    ) -> None:
        if not base_url.startswith("https://"):
            raise ValueError("public API base URL must use HTTPS")
        if timeout_seconds <= 0 or min_request_interval_seconds < 0 or max_retries < 0:
            raise ValueError("invalid HTTP client timing configuration")
        self.base_url = base_url.rstrip("/")
        self._is_mexc_api = (urlsplit(self.base_url).hostname or "").lower() == "api.mexc.com"
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.min_request_interval_seconds = min_request_interval_seconds
        self.max_retries = max_retries
        self._last_request_at = 0.0
        self._request_schedule_lock = threading.Lock()

    def get_json(self, path: str, params: dict[str, str] | None = None) -> Any:
        if not path.startswith("/") or "://" in path:
            raise ValueError("path must be a relative absolute-path component")
        query = f"?{urlencode(params)}" if params else ""
        url = f"{self.base_url}{path}{query}"
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            # Reserve request start times under a short lock, but do not hold
            # it during network I/O. Concurrent callers can overlap in-flight
            # requests while respecting the shared per-client rate ceiling.
            with self._request_schedule_lock:
                wait = self.min_request_interval_seconds - (
                    time.monotonic() - self._last_request_at
                )
                if wait > 0:
                    time.sleep(wait)
                self._last_request_at = time.monotonic()
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": self.user_agent,
                },
                method="GET",
            )
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    raw = response.read()
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise PublicApiError(f"non-JSON response from {path}") from exc

                # MEXC Futures reports throttling in a successful HTTP response
                # as JSON code 510. Treat it like HTTP 429 and back off before
                # returning the final response to callers after retries expire.
                if (
                    self._is_mexc_api
                    and isinstance(payload, dict)
                    and str(payload.get("code")) == "510"
                ):
                    last_error = PublicApiError(
                        f"MEXC rate limit from {path}: {payload.get('message', payload)!r}"
                    )
                    if attempt < self.max_retries:
                        time.sleep(min(30.0, 2.0 ** (attempt + 1)))
                        continue
                return payload
            except HTTPError as exc:
                last_error = exc
                retryable = exc.code == 429 or 500 <= exc.code <= 599
                if not retryable or attempt >= self.max_retries:
                    body = exc.read(500).decode("utf-8", errors="replace")
                    raise PublicApiError(
                        f"HTTP {exc.code} from {path}: {body}"
                    ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise PublicApiError(f"transport failure from {path}: {exc}") from exc

            time.sleep(min(2.0, 0.25 * (2**attempt)))

        raise PublicApiError(f"request failed for {path}: {last_error}")


@dataclass(frozen=True, slots=True)
class TickerSnapshot:
    exchange: Exchange
    symbol: str
    bid: Decimal
    ask: Decimal
    last: Decimal | None
    turnover_24h_usdt: Decimal
    timestamp_ms: int
    received_timestamp_ms: int
    bid_qty_native: Decimal | None = None
    ask_qty_native: Decimal | None = None

    def __post_init__(self) -> None:
        if self.bid <= ZERO or self.ask <= ZERO or self.bid >= self.ask:
            raise ValueError(f"{self.exchange.value} {self.symbol}: invalid best bid/ask")
        if self.turnover_24h_usdt < ZERO:
            raise ValueError("24h turnover cannot be negative")
        if self.timestamp_ms <= 0 or self.received_timestamp_ms <= 0:
            raise ValueError("ticker timestamps must be positive")

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")


def _decimal(record: dict[str, Any], key: str, *, required: bool = True) -> Decimal | None:
    value = record.get(key)
    if value is None or value == "":
        if required:
            raise ValueError(f"required API field {key!r} is missing")
        return None
    return as_decimal(value, field_name=key)


def _integer(
    record: dict[str, Any],
    key: str,
    *,
    required: bool = True,
    allow_zero: bool = False,
) -> int | None:
    value = record.get(key)
    if value is None or value == "":
        if required:
            raise ValueError(f"required API field {key!r} is missing")
        return None
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"API field {key!r} must be an integer") from exc
    if result < 0 or (result == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"API field {key!r} must be {qualifier}")
    return result


def _bitget_data(payload: Any) -> Any:
    if not isinstance(payload, dict) or payload.get("code") != "00000":
        raise PublicApiError(f"Bitget API error: {payload!r}")
    if "data" not in payload:
        raise PublicApiError("Bitget response omitted data")
    return payload["data"]


def _mexc_data(payload: Any) -> Any:
    if not isinstance(payload, dict):
        raise PublicApiError("MEXC response must be a JSON object")
    if payload.get("success") is False:
        raise PublicApiError(f"MEXC API error: {payload!r}")
    code = payload.get("code")
    if code not in (None, 0, "0"):
        raise PublicApiError(f"MEXC API error code {code}: {payload!r}")
    if "data" not in payload:
        # The legacy MEXC depth endpoint returns its book fields at the root.
        return payload
    return payload["data"]


def parse_bitget_contracts(payload: Any) -> tuple[ContractSpec, ...]:
    """Parse GET /api/v2/mix/market/contracts?productType=USDT-FUTURES.

    The product endpoint itself establishes USDT-M product type. The parser
    still verifies quoteCoin and supportMarginCoins and preserves delivery
    listings separately from perpetuals.
    """
    rows = _bitget_data(payload)
    if not isinstance(rows, list):
        raise PublicApiError("Bitget contract data must be an array")
    specs: list[ContractSpec] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Bitget contract row must be an object")
        support_margin = row.get("supportMarginCoins") or []
        if not isinstance(support_margin, list):
            raise ValueError(f"{row.get('symbol')}: supportMarginCoins must be an array")
        quote_coin = str(row.get("quoteCoin", "")).upper()
        base_coin = str(row.get("baseCoin", "")).upper()
        symbol = str(row.get("symbol", ""))
        if not symbol or not base_coin or not quote_coin:
            raise ValueError("Bitget contract row omitted symbol/baseCoin/quoteCoin")

        price_end_step = _decimal(row, "priceEndStep")
        price_place = _integer(row, "pricePlace", allow_zero=True)
        assert price_end_step is not None and price_place is not None
        tick_size = price_end_step.scaleb(-price_place)
        status = str(row.get("symbolStatus", "unknown"))
        specs.append(
            ContractSpec(
                exchange=Exchange.BITGET,
                symbol=symbol,
                base_asset=base_coin,
                quote_asset=quote_coin,
                settle_asset="USDT",
                is_perpetual=str(row.get("symbolType", "")).lower() == "perpetual",
                is_linear=quote_coin == "USDT" and "USDT" in {
                    str(x).upper() for x in support_margin
                },
                quantity_unit=QuantityUnit.BASE_ASSET,
                contract_size_base=Decimal("1"),
                min_order_qty=_decimal(row, "minTradeNum"),  # base units
                qty_step=_decimal(row, "sizeMultiplier"),  # base units
                min_notional_usdt=_decimal(row, "minTradeUSDT", required=False),
                tick_size=tick_size,
                maker_fee_rate=_decimal(row, "makerFeeRate"),
                taker_fee_rate=_decimal(row, "takerFeeRate"),
                status=status,
                api_trading_allowed=status == "normal",
            )
        )
    return tuple(specs)


_MEXC_STATES = {
    0: "enabled",
    1: "delivery",
    2: "completed",
    3: "offline",
    4: "pause",
}


def parse_mexc_contracts(payload: Any) -> tuple[ContractSpec, ...]:
    """Parse GET /api/v1/contract/detail.

    MEXC order quantities are contract counts. contractSize is the base-asset
    amount represented by one contract. volUnit/minVol are in contract units.
    """
    rows = _mexc_data(payload)
    if not isinstance(rows, list):
        raise PublicApiError("MEXC contract data must be an array")
    specs: list[ContractSpec] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("MEXC contract row must be an object")
        symbol = str(row.get("symbol", ""))
        base_coin = str(row.get("baseCoin", "")).upper()
        quote_coin = str(row.get("quoteCoin", "")).upper()
        settle_coin = str(row.get("settleCoin", "")).upper()
        if not symbol or not base_coin or not quote_coin or not settle_coin:
            raise ValueError("MEXC contract row omitted symbol/baseCoin/quoteCoin/settleCoin")

        future_type = _integer(row, "futureType", required=False)
        if future_type is None:
            # Unknown product type is not silently treated as a perpetual.
            future_type = -1
        state_value = row.get("state")
        try:
            state_number = int(state_value) if state_value is not None else -1
        except (TypeError, ValueError):
            state_number = -1
        state = _MEXC_STATES.get(state_number, f"unknown_state:{state_value}")
        api_allowed = row.get("apiAllowed") is True

        specs.append(
            ContractSpec(
                exchange=Exchange.MEXC,
                symbol=symbol,
                base_asset=base_coin,
                quote_asset=quote_coin,
                settle_asset=settle_coin,
                is_perpetual=future_type == 1,
                # The public contract schema has no explicit inverse flag.
                # USDT quote + USDT settlement is the documented linear format.
                is_linear=quote_coin == "USDT" and settle_coin == "USDT",
                quantity_unit=QuantityUnit.CONTRACTS,
                contract_size_base=_decimal(row, "contractSize"),
                min_order_qty=_decimal(row, "minVol"),
                qty_step=_decimal(row, "volUnit"),
                # MEXC does not return a fixed quote minimum in contract detail.
                # The minimum quote amount is minVol * contractSize * live price.
                min_notional_usdt=None,
                tick_size=_decimal(row, "priceUnit"),
                maker_fee_rate=_decimal(row, "makerFeeRate"),
                taker_fee_rate=_decimal(row, "takerFeeRate"),
                status=state,
                api_trading_allowed=api_allowed,
            )
        )
    return tuple(specs)


def _rows_from_tickers(payload: Any, exchange: Exchange) -> list[dict[str, Any]]:
    if exchange is Exchange.BITGET:
        rows = _bitget_data(payload)
    else:
        rows = _mexc_data(payload)
    if isinstance(rows, dict):
        # A few MEXC API variants return a single ticker object when symbol is set.
        rows = [rows]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PublicApiError(f"{exchange.value} ticker data must be an object array")
    return rows


def parse_bitget_tickers(
    payload: Any,
    received_timestamp_ms: int,
    issues: list[dict[str, str]] | None = None,
) -> dict[str, TickerSnapshot]:
    result: dict[str, TickerSnapshot] = {}
    for row in _rows_from_tickers(payload, Exchange.BITGET):
        symbol = str(row.get("symbol", ""))
        try:
            if not symbol:
                raise ValueError("ticker row omitted symbol")
            bid_qty = _decimal(row, "bidSz", required=False)
            ask_qty = _decimal(row, "askSz", required=False)
            ticker = TickerSnapshot(
                exchange=Exchange.BITGET,
                symbol=symbol,
                bid=_decimal(row, "bidPr"),
                ask=_decimal(row, "askPr"),
                last=_decimal(row, "lastPr", required=False),
                turnover_24h_usdt=_decimal(row, "quoteVolume"),
                timestamp_ms=_integer(row, "ts"),
                received_timestamp_ms=received_timestamp_ms,
                bid_qty_native=bid_qty,
                ask_qty_native=ask_qty,
            )
            result[symbol] = ticker
        except (ValueError, TypeError) as exc:
            if issues is not None:
                issues.append({
                    "exchange": "bitget",
                    "symbol": symbol or "<missing>",
                    "error": str(exc),
                    "available_fields": ",".join(sorted(row)),
                })
    return result


def parse_mexc_tickers(
    payload: Any,
    received_timestamp_ms: int,
    issues: list[dict[str, str]] | None = None,
) -> dict[str, TickerSnapshot]:
    result: dict[str, TickerSnapshot] = {}
    for row in _rows_from_tickers(payload, Exchange.MEXC):
        symbol = str(row.get("symbol", ""))
        try:
            if not symbol:
                raise ValueError("ticker row omitted symbol")
            ticker = TickerSnapshot(
                exchange=Exchange.MEXC,
                symbol=symbol,
                bid=_decimal(row, "bid1"),
                ask=_decimal(row, "ask1"),
                last=_decimal(row, "lastPrice", required=False),
                turnover_24h_usdt=_decimal(row, "amount24"),
                timestamp_ms=_integer(row, "timestamp"),
                received_timestamp_ms=received_timestamp_ms,
            )
            result[symbol] = ticker
        except (ValueError, TypeError) as exc:
            if issues is not None:
                issues.append({
                    "exchange": "mexc",
                    "symbol": symbol or "<missing>",
                    "error": str(exc),
                    "available_fields": ",".join(sorted(row)),
                })
    return result


def parse_bitget_depth(
    payload: Any,
    *,
    symbol: str,
    received_timestamp_ms: int,
) -> OrderBook:
    data = _bitget_data(payload)
    if not isinstance(data, dict):
        raise PublicApiError("Bitget depth data must be an object")
    ts = _integer(data, "ts")
    assert ts is not None
    return OrderBook(
        exchange=Exchange.BITGET,
        symbol=symbol,
        exchange_timestamp_ms=ts,
        received_timestamp_ms=received_timestamp_ms,
        bids=_parse_levels(data.get("bids"), scale=Decimal("1")),
        asks=_parse_levels(data.get("asks"), scale=Decimal("1")),
    )


def parse_mexc_depth(
    payload: Any,
    *,
    contract: ContractSpec,
    received_timestamp_ms: int,
) -> OrderBook:
    data = _mexc_data(payload)
    if not isinstance(data, dict):
        raise PublicApiError("MEXC depth data must be an object")
    ts = _integer(data, "timestamp")
    assert ts is not None
    return OrderBook(
        exchange=Exchange.MEXC,
        symbol=contract.symbol,
        exchange_timestamp_ms=ts,
        received_timestamp_ms=received_timestamp_ms,
        bids=_parse_levels(data.get("bids"), scale=contract.contract_size_base),
        asks=_parse_levels(data.get("asks"), scale=contract.contract_size_base),
    )


def _parse_levels(rows: Any, *, scale: Decimal) -> tuple[BookLevel, ...]:
    if not isinstance(rows, list):
        raise ValueError("order-book side must be an array")
    levels: list[BookLevel] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise ValueError("order-book level must contain price and quantity")
        price = as_decimal(row[0], field_name="book.price")
        native_qty = as_decimal(row[1], field_name="book.quantity")
        levels.append(BookLevel(price=price, quantity_base=native_qty * scale))
    # Exchange APIs generally return sorted data; sort defensively and validate
    # crossing/duplicates separately. Do not merge duplicate price levels here.
    return tuple(levels)


class BitgetPublicAdapter:
    """Unauthenticated public Bitget USDT-M market endpoints."""

    def __init__(self, client: PublicRestClient | None = None) -> None:
        self.client = client or PublicRestClient(
            base_url="https://api.bitget.com",
            min_request_interval_seconds=0.07,
        )

    def server_time_ms(self) -> int:
        """Return Bitget Classic public server time in Unix milliseconds."""
        payload = self.client.get_json("/api/v2/public/time")
        data = _bitget_data(payload)
        if not isinstance(data, dict):
            raise PublicApiError("Bitget server time response data must be an object")
        result = _integer(data, "serverTime")
        assert result is not None
        return result

    def contracts(self) -> tuple[ContractSpec, ...]:
        payload = self.client.get_json(
            "/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"}
        )
        return parse_bitget_contracts(payload)

    def tickers(
        self, issues: list[dict[str, str]] | None = None
    ) -> dict[str, TickerSnapshot]:
        payload = self.client.get_json(
            "/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"}
        )
        received = time.time_ns() // 1_000_000
        return parse_bitget_tickers(payload, received, issues)

    def depth(self, contract: ContractSpec, *, limit: str = "50") -> tuple[OrderBook, dict[str, Any]]:
        payload = self.client.get_json(
            "/api/v2/mix/market/merge-depth",
            {
                "productType": "USDT-FUTURES",
                "symbol": contract.symbol,
                "precision": "scale0",
                "limit": limit,
            },
        )
        received = time.time_ns() // 1_000_000
        return (
            parse_bitget_depth(payload, symbol=contract.symbol, received_timestamp_ms=received),
            payload,
        )


# MEXC API Futures schedule effective 2026-06-01: maker 0.06%, taker 0.08%.
# The API schedule supersedes web/app promotions and is not account-tier data.
MEXC_API_MAKER_FEE_RATE = Decimal("0.0006")
MEXC_API_TAKER_FEE_RATE = Decimal("0.0008")


def _apply_mexc_api_fee_floors(
    contracts: tuple[ContractSpec, ...],
) -> tuple[ContractSpec, ...]:
    """Apply the published API-only fee schedule as a conservative floor."""
    return tuple(
        replace(
            contract,
            maker_fee_rate=max(contract.maker_fee_rate, MEXC_API_MAKER_FEE_RATE),
            taker_fee_rate=max(contract.taker_fee_rate, MEXC_API_TAKER_FEE_RATE),
        )
        for contract in contracts
    )


class MexcPublicAdapter:
    """Unauthenticated public MEXC perpetual-contract market endpoints."""

    def __init__(self, client: PublicRestClient | None = None) -> None:
        self.client = client or PublicRestClient(
            base_url="https://api.mexc.com",
            min_request_interval_seconds=0.13,
            max_retries=4,
        )

    def server_time_ms(self) -> int:
        """Return MEXC contract server time from the public ping endpoint."""
        payload = self.client.get_json("/api/v1/contract/ping")
        data = _mexc_data(payload)
        try:
            result = int(data)
        except (TypeError, ValueError) as exc:
            raise PublicApiError(f"invalid MEXC server time payload: {data!r}") from exc
        if result <= 0:
            raise PublicApiError(f"invalid MEXC server time value: {result}")
        return result

    def contracts(self) -> tuple[ContractSpec, ...]:
        """Return the broad public perpetual-contract catalog.

        The legacy /detail endpoint has previously returned a larger contract
        catalog than the country-aware detail/country endpoint. Both sources
        are kept separately by the audit so regional restrictions never
        silently narrow source-universe membership.
        """
        payload = self.client.get_json("/api/v1/contract/detail")
        return _apply_mexc_api_fee_floors(parse_mexc_contracts(payload))

    def country_contracts(self) -> tuple[ContractSpec, ...]:
        """Return the current country-aware contract configuration overlay."""
        payload = self.client.get_json("/api/v1/contract/detail/country")
        return _apply_mexc_api_fee_floors(parse_mexc_contracts(payload))

    def tickers(
        self, issues: list[dict[str, str]] | None = None
    ) -> dict[str, TickerSnapshot]:
        payload = self.client.get_json("/api/v1/contract/ticker")
        received = time.time_ns() // 1_000_000
        return parse_mexc_tickers(payload, received, issues)

    def depth(
        self, contract: ContractSpec, *, limit: str = "20"
    ) -> tuple[OrderBook, dict[str, Any]]:
        path = f"/api/v1/contract/depth/{quote(contract.symbol, safe='')}"
        payload = self.client.get_json(path, {"limit": limit})
        received = time.time_ns() // 1_000_000
        return (
            parse_mexc_depth(
                payload,
                contract=contract,
                received_timestamp_ms=received,
            ),
            payload,
        )
