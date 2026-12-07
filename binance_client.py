from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any, Dict, Iterable, Mapping, MutableMapping, Sequence

import hashlib
import hmac
import json
import logging
import re
import time
import urllib.parse

import requests

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v3"


@dataclass(slots=True)
class SymbolFilters:
    symbol: str
    lot_step: float
    min_qty: float
    max_qty: float
    min_notional: float
    price_tick: float
    max_notional: float = 0.0

    @classmethod
    def from_exchange(cls, payload: Mapping[str, Any]) -> "SymbolFilters":
        filters: Dict[str, Mapping[str, Any]] = {f["filterType"]: f for f in payload.get("filters", [])}
        lot = filters.get("LOT_SIZE", {})
        price = filters.get("PRICE_FILTER", {})
        min_notional = filters.get("MIN_NOTIONAL", {})
        notional = filters.get("NOTIONAL", {})
        minimum_notional = max(
            float(min_notional.get("minNotional", "0")),
            float(notional.get("minNotional", "0")),
        )
        maximum_notional = float(notional.get("maxNotional", "0"))
        return cls(
            symbol=str(payload["symbol"]),
            lot_step=float(lot.get("stepSize", "1")),
            min_qty=float(lot.get("minQty", "0")),
            max_qty=float(lot.get("maxQty", "0")),
            min_notional=minimum_notional,
            price_tick=float(price.get("tickSize", "0.01")),
            max_notional=maximum_notional,
        )


@dataclass(slots=True)
class SimpleEarnProduct:
    product_id: str
    asset: str
    status: str
    can_purchase: bool
    can_redeem: bool
    can_fast_redeem: bool
    min_purchase_amount: float
    max_purchase_amount: float | None
    purchase_limit_per_user: float | None
    purchase_limit_per_day: float | None
    left_quota: float | None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "SimpleEarnProduct":
        def _float(value: Any | None) -> float | None:
            if value in (None, ""):
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        return cls(
            product_id=str(payload.get("productId")),
            asset=str(payload.get("asset", "")).upper(),
            status=str(payload.get("status", "")),
            can_purchase=bool(payload.get("canPurchase", False)),
            can_redeem=bool(payload.get("canRedeem", False)),
            can_fast_redeem=bool(payload.get("canFastRedeem", False)),
            min_purchase_amount=float(payload.get("minPurchaseAmount", "0") or 0),
            max_purchase_amount=_float(payload.get("maxPurchaseAmount")),
            purchase_limit_per_user=_float(payload.get("purchaseLimitPerUser")),
            purchase_limit_per_day=_float(payload.get("purchaseLimitPerDay")),
            left_quota=_float(payload.get("leftQuota")) or _float(payload.get("fastRedeemQuota")),
        )


@dataclass(slots=True)
class SimpleEarnPosition:
    product_id: str
    asset: str
    total_amount: float
    redeemable_amount: float
    can_fast_redeem: bool

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "SimpleEarnPosition":
        def _float(value: Any | None) -> float:
            if value in (None, ""):
                return 0.0
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0

        return cls(
            product_id=str(payload.get("productId")),
            asset=str(payload.get("asset", "")).upper(),
            total_amount=_float(payload.get("totalAmount") or payload.get("amount")),
            redeemable_amount=_float(payload.get("redeemableAmount") or payload.get("totalAmount")),
            can_fast_redeem=bool(payload.get("canFastRedeem", False)),
        )


@dataclass(slots=True)
class Balance:
    asset: str
    free: float
    locked: float

    @property
    def total(self) -> float:
        return self.free + self.locked


def create_signature(secret: str, query_string: str) -> str:
    return hmac.new(secret.encode(), query_string.encode(), hashlib.sha256).hexdigest()


class BinanceAPIError(requests.HTTPError):
    """HTTP error with safe Binance diagnostics and no request/response dump."""

    def __init__(
        self,
        *,
        status_code: int,
        code: int | None = None,
        message: str | None = None,
        sensitive_values: Sequence[str] = (),
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = _sanitize_api_error_message(message, sensitive_values)
        detail = f"Binance API HTTP {status_code}"
        if code is not None:
            detail += f" code={code}"
        if self.message:
            detail += f" message={self.message}"
        super().__init__(detail)


def _sanitize_api_error_message(
    message: object, sensitive_values: Sequence[str] = ()
) -> str | None:
    if not isinstance(message, str):
        return None
    normalized = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", message).split())
    normalized = re.sub(r"https?://\S+", "[URL]", normalized, flags=re.IGNORECASE)
    normalized = re.sub(
        r"\b(api[\s_-]?key|signature)\s*[:=]\s*[^\s,;]+",
        r"\1=[REDACTED]",
        normalized,
        flags=re.IGNORECASE,
    )
    for value in sorted((value for value in sensitive_values if value), key=len, reverse=True):
        normalized = re.sub(re.escape(value), "[REDACTED]", normalized, flags=re.IGNORECASE)
    return normalized[:160] or None


def _binance_error_code(payload: Mapping[str, Any] | None) -> int | None:
    if payload is None:
        return None
    value = payload.get("code")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,8}", value):
        return int(value)
    return None


def _flatten_sensitive_values(value: Any) -> Iterable[str]:
    if value is None:
        return
    yield str(value)
    if isinstance(value, Mapping):
        for nested_value in value.values():
            yield from _flatten_sensitive_values(nested_value)
    elif isinstance(value, (list, tuple, set)):
        for nested_value in value:
            yield from _flatten_sensitive_values(nested_value)


class BinanceClient:
    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        base_url: str,
        recv_window: int = 5000,
        timeout: int = 15,
        max_retries: int = 3,
        session: requests.Session | None = None,
    ) -> None:
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.recv_window = recv_window
        self.session = session or requests.Session()
        self.session.headers.update({"X-MBX-APIKEY": api_key})
        self._timestamp_offset_ms = 0
        self.last_simple_earn_positions_complete = False
        self.last_simple_earn_position_amounts: dict[tuple[str, str], Decimal] | None = None

    def close(self) -> None:
        self.session.close()

    # --- public REST helpers -------------------------------------------------
    def get_exchange_info(self, symbols: Sequence[str] | None = None) -> Dict[str, SymbolFilters]:
        params: Dict[str, Any] = {}
        if symbols:
            params["symbols"] = json.dumps(list(symbols))
        data = self._request("GET", f"{API_PREFIX}/exchangeInfo", params=params, signed=False)
        result: Dict[str, SymbolFilters] = {}
        for symbol_payload in data.get("symbols", []):
            filt = SymbolFilters.from_exchange(symbol_payload)
            result[filt.symbol] = filt
        return result

    def get_account_balances(self) -> list[Balance]:
        account = self._request("GET", f"{API_PREFIX}/account", signed=True)
        balances = []
        for entry in account.get("balances", []):
            free = float(entry.get("free", "0"))
            locked = float(entry.get("locked", "0"))
            if free == 0.0 and locked == 0.0:
                continue
            balances.append(Balance(asset=entry["asset"], free=free, locked=locked))
        return balances

    def get_prices(self, symbols: Sequence[str] | None = None) -> Dict[str, float]:
        params: Dict[str, Any] = {}
        if symbols:
            params["symbols"] = json.dumps(list(symbols))
        payload = self._request("GET", f"{API_PREFIX}/ticker/price", params=params, signed=False)
        prices: Dict[str, float] = {}
        if isinstance(payload, list):
            iterable: Iterable[Mapping[str, Any]] = payload
        else:
            iterable = [payload]
        for item in iterable:
            prices[str(item["symbol"])] = float(item["price"])
        return prices

    def place_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        price: float | None = None,
        client_order_id: str | None = None,
        time_in_force: str = "GTC",
        response_type: str = "FULL",
    ) -> Mapping[str, Any]:
        params: Dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "timestamp": self._timestamp_ms(),
            "recvWindow": self.recv_window,
        }
        if response_type:
            params["newOrderRespType"] = response_type
        if client_order_id:
            params["newClientOrderId"] = client_order_id

        if order_type == "MARKET":
            params["quantity"] = _format_decimal(quantity)
        else:
            params["quantity"] = _format_decimal(quantity)
            if price is None:
                raise ValueError("Limit orders require price")
            params["price"] = _format_decimal(price)
            params["timeInForce"] = time_in_force

        return self._request("POST", f"{API_PREFIX}/order", params=params, signed=True)

    # --- Simple Earn helpers -----------------------------------------------
    def get_simple_earn_flexible_products(self, asset: str | None = None) -> Dict[str, SimpleEarnProduct]:
        params: Dict[str, Any] = {"current": 1, "size": 100}
        if asset:
            params["asset"] = asset.upper()
        payload = self._request("GET", "/sapi/v1/simple-earn/flexible/list", params=params, signed=True)
        rows = payload.get("rows") if isinstance(payload, Mapping) else payload
        products: Dict[str, SimpleEarnProduct] = {}
        if isinstance(rows, list):
            for item in rows:
                if not isinstance(item, Mapping):
                    continue
                product = SimpleEarnProduct.from_payload(item)
                products[product.product_id] = product
        return products

    def get_simple_earn_flexible_positions(self) -> list[SimpleEarnPosition]:
        self.last_simple_earn_positions_complete = False
        self.last_simple_earn_position_amounts = None
        params: Dict[str, Any] = {"current": 1, "size": 100}
        payload = self._request("GET", "/sapi/v1/simple-earn/flexible/position", params=params, signed=True)
        self.last_simple_earn_positions_complete, self.last_simple_earn_position_amounts = _validate_earn_position_payload(payload)
        rows = payload.get("rows") if isinstance(payload, Mapping) else payload
        positions: list[SimpleEarnPosition] = []
        if isinstance(rows, list):
            for item in rows:
                if not isinstance(item, Mapping):
                    continue
                positions.append(SimpleEarnPosition.from_payload(item))
        return positions

    def redeem_simple_earn_flexible(
        self,
        *,
        product_id: str,
        amount: float,
        fast: bool | None = None,
    ) -> Mapping[str, Any]:
        if fast is not None:
            logger.warning(
                "Ignoring deprecated Simple Earn redeem fast argument; "
                "the Flexible Redeem API has no FAST/STANDARD selector"
            )
        params: Dict[str, Any] = {
            "productId": product_id,
            "amount": _format_decimal(amount),
            "destAccount": "SPOT",
        }
        return self._request("POST", "/sapi/v1/simple-earn/flexible/redeem", params=params, signed=True)

    def subscribe_simple_earn_flexible(self, *, product_id: str, amount: float) -> Mapping[str, Any]:
        params: Dict[str, Any] = {"productId": product_id, "amount": _format_decimal(amount)}
        return self._request("POST", "/sapi/v1/simple-earn/flexible/subscribe", params=params, signed=True)

    # --- internal helpers ----------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        params: MutableMapping[str, Any] | None = None,
        *,
        signed: bool,
    ) -> Mapping[str, Any]:
        url = f"{self.base_url}{path}"
        params = params or {}
        for attempt in range(self.max_retries):
            prepared_params = dict(params)
            if signed:
                prepared_params.setdefault("timestamp", self._timestamp_ms())
                prepared_params.setdefault("recvWindow", self.recv_window)
                query = urllib.parse.urlencode(prepared_params, doseq=True)
                signature = create_signature(self.api_secret, query)
                prepared_params["signature"] = signature
            response = self.session.request(
                method=method,
                url=url,
                params=None if method.upper() == "POST" else prepared_params,
                data=prepared_params if method.upper() == "POST" else None,
                timeout=self.timeout,
            )
            if response.status_code >= 400:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                error_payload = payload if isinstance(payload, Mapping) else None
                error_code = _binance_error_code(error_payload)
                if response.status_code == 400 and error_code == -1021:
                    logger.warning("Binance timestamp drift detected, syncing time")
                    self._sync_timestamp()
                    continue
            if response.status_code in {418, 429} and attempt < self.max_retries - 1:
                sleep_for = 2 ** attempt
                logger.warning("Rate limited by Binance, backing off for %s seconds", sleep_for)
                time.sleep(sleep_for)
                continue
            if response.status_code >= 400:
                message = error_payload.get("msg") if error_payload is not None else None
                raise BinanceAPIError(
                    status_code=response.status_code,
                    code=error_code,
                    message=message if isinstance(message, str) else None,
                    sensitive_values=list(
                        _flatten_sensitive_values(prepared_params)
                    )
                    + [
                        self.api_secret,
                        self.session.headers.get("X-MBX-APIKEY", ""),
                    ],
                )
            return response.json()
        raise RuntimeError("Exceeded maximum retries while calling Binance API")

    def _timestamp_ms(self) -> int:
        return int(time.time() * 1000) + self._timestamp_offset_ms

    def _sync_timestamp(self) -> None:
        response = self.session.get(f"{self.base_url}{API_PREFIX}/time", timeout=self.timeout)
        response.raise_for_status()
        server_time = int(response.json()["serverTime"])
        self._timestamp_offset_ms = server_time - int(time.time() * 1000)


def _validate_earn_position_payload(payload: Any) -> tuple[bool, dict[tuple[str, str], Decimal]]:
    amounts: dict[tuple[str, str], Decimal] = {}
    asset_amounts: dict[str, list[Decimal]] = {}
    asset_float_totals: dict[str, float] = {}
    try:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("rows"), list):
            return False, amounts
        rows = payload["rows"]
        total = payload.get("total")
        if isinstance(total, bool) or not isinstance(total, (int, str)):
            return False, amounts
        if not str(total).isdigit() or int(total) != len(rows):
            return False, amounts
        for row in rows:
            if not isinstance(row, Mapping):
                return False, {}
            product, asset = row.get("productId"), row.get("asset")
            if not isinstance(product, str) or not product or not isinstance(asset, str) or not asset:
                return False, {}
            def quantity(value: Any) -> Decimal:
                if isinstance(value, (bool, float)) or value is None or value == "":
                    raise ValueError("invalid quantity")
                result = Decimal(str(value))
                if not result.is_finite() or result < 0:
                    raise ValueError("invalid quantity")
                return result

            total_value = row.get("totalAmount")
            fallback_value = row.get("amount")
            has_total = total_value is not None and total_value != ""
            has_fallback = fallback_value is not None and fallback_value != ""
            if not has_total and not has_fallback:
                return False, {}
            amount = quantity(total_value if has_total else fallback_value)
            if has_total and has_fallback and quantity(fallback_value) != amount:
                return False, {}
            parsed_amount = Decimal.from_float(float(total_value or fallback_value or 0))
            if not parsed_amount.is_finite():
                return False, {}
            precision = max(
                28,
                max(amount.adjusted(), parsed_amount.adjusted())
                - min(amount.as_tuple().exponent, parsed_amount.as_tuple().exponent, -8)
                + 3,
            )
            if precision > 10000:
                return False, {}
            with localcontext() as context:
                context.prec = precision
                if abs(amount - parsed_amount) > Decimal("0.00000001"):
                    return False, {}
            if "redeemableAmount" in row:
                redeemable = quantity(row["redeemableAmount"])
                if redeemable > amount:
                    return False, {}
            key = (product, asset.upper())
            if key in amounts:
                return False, {}
            amounts[key] = amount
            asset_amounts.setdefault(key[1], []).append(amount)
            asset_float_totals[key[1]] = asset_float_totals.get(key[1], 0.0) + float(parsed_amount)
        for asset, values in asset_amounts.items():
            float_total = Decimal.from_float(asset_float_totals[asset])
            if not float_total.is_finite():
                return False, {}
            quantities = [*values, float_total]
            precision = max(
                28,
                max(value.adjusted() for value in quantities)
                - min(*(value.as_tuple().exponent for value in quantities), -8)
                + len(str(len(values))) + 3,
            )
            if precision > 10000:
                return False, {}
            with localcontext() as context:
                context.prec = precision
                if abs(sum(values, Decimal(0)) - float_total) > Decimal("0.00000001"):
                    return False, {}
        return True, amounts
    except Exception:
        return False, {}


def _format_decimal(value: float) -> str:
    return f"{value:.10f}".rstrip("0").rstrip(".")


__all__ = [
    "Balance",
    "BinanceAPIError",
    "BinanceClient",
    "SimpleEarnPosition",
    "SimpleEarnProduct",
    "SymbolFilters",
    "create_signature",
]
