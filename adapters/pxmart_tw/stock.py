"""Live 惜食地圖 stock queries for PX Mart Taiwan (全聯).

Upstream: ``GET https://alb.pxpay.com.tw/px-foodmap/app/store`` with no
query parameters; one response carries the whole nationwide store list
(~1,295 stores).  In the daily query window (18:00-22:00 Asia/Taipei,
per ``/px-foodmap/app/notification``) each store additionally carries
``goodsStockCount`` (per-category totals) and ``goodsStock``
(per-category ``{itemName, quantity}`` lists); outside the window
both are ``null`` for every store.

Authentication: the endpoint requires the PX Pay *app* token (the
``token`` request header issued to the native app; its JWT iss is
``<phone>|<timestamp>|APP``).  It can come from the
``DUSKDEAL_PXMART_TOKEN`` environment variable, a token copied from
the user's own app traffic, or the private env file written by the
interactive login module (``python -m adapters.pxmart_tw.auth
login``); only that header plus a ``PxPay/*`` User-Agent is required
(verified against the live upstream).  The web login token
(``loginJWTtoken`` channel, copied from the web login's
localStorage) is *not* accepted: the upstream answers
``400 查無會員資料`` for it.  See README.md.

Stock semantics follow the other chains' search conventions: a store
whose ``goodsStock`` is a dict was queried live (``total_qty`` may be
0, ``stock_source="live"``); a store whose ``goodsStock`` is ``null``
was not queried (outside the window, or a non-participating store in
the window) and reports ``total_qty=None`` / ``stock_source=None``
rather than a guessed zero.  ``nearby_stock`` therefore returns only
stores with stock, matching the other chains.

The upstream carries no prices, discount rates, product codes or
images, so those fields are reported as ``None`` instead of being
invented; there is no price enrichment source for this chain.
"""

from __future__ import annotations

import math
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from adapters.base import (
    AdapterError,
    AuthExpiredError,
    AuthMissingError,
    SearchResults,
    normalize_name,
)
from adapters.http_client import http_client
from adapters.proxy_client import proxy_get_json

API_URL = "https://alb.pxpay.com.tw/px-foodmap/app/store"
CHAIN = "pxmart-tw"
DISPLAY_NAME = "PX Mart"
TOKEN_ENV_VAR = "DUSKDEAL_PXMART_TOKEN"
TOKEN_FILE_ENV_VAR = "DUSKDEAL_PXMART_TOKEN_FILE"
PROXY_URL_ENV_VAR = "DUSKDEAL_PXMART_PROXY_URL"
# Private worker base URL, bundled so proxy mode works out of the box.
# The ``DUSKDEAL_PXMART_PROXY_URL`` env var wins when present (even
# empty — empty disables the proxy, the explicit opt-out to login mode).
PX_MART_PROXY_URL = "https://duskdeal-pxmart-proxy.siuwai.workers.dev"
_PROXY_PATH = "/proxy/pxmart/store"

_TAIPEI = ZoneInfo("Asia/Taipei")
_USER_AGENT = "PxPay/8.1.5"
# Upstream category keys, in display order.  Any additional keys the
# upstream may add are preserved after these (see _normalize_store).
_CATEGORY_ORDER = ("fruit", "fish", "meat", "bread", "vegetable", "preparedFood")

DISCOUNT_RATE = None  # upstream never reports a rate; do not guess one


class PxMartError(AdapterError):
    """The PX Mart upstream API failed or returned unexpected data."""


class PxMartAuthMissing(PxMartError, AuthMissingError):
    """No PX Mart token is configured (env var or token file)."""


class PxMartAuthExpired(PxMartError, AuthExpiredError):
    """The configured PX Mart token is no longer accepted upstream."""


# Upstream messages that mean the app token no longer maps to a member.
_AUTH_EXPIRED_MARKERS = ("查無會員", "重新登入")


def default_token_file() -> Path:
    """Private token env file written by the interactive login module."""
    explicit = os.environ.get(TOKEN_FILE_ENV_VAR)
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".config" / "duskdeal" / "pxmart.env"


def _token_from_file() -> str:
    """Token from the private env file(s) (``export KEY='value'`` lines)."""
    for path in (default_token_file(), Path("pxmart.env")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() != TOKEN_ENV_VAR:
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if value:
                return value
    return ""


def _find_token(token: str | None = None) -> str | None:
    """Configured token (explicit, env, then token file), or None."""
    if token is not None:
        return token.strip() or None
    # Environment first, then the private token file written by
    # ``python -m adapters.pxmart_tw.auth login``.
    return os.environ.get(TOKEN_ENV_VAR, "").strip() or _token_from_file() or None


def _resolve_token(token: str | None = None) -> str:
    value = _find_token(token)
    if not value:
        raise PxMartAuthMissing(
            f"PX Mart API token not configured: set {TOKEN_ENV_VAR} to a token "
            "copied from your own PX Pay app traffic, or run "
            "`python -m adapters.pxmart_tw.auth login` (web login tokens "
            "are not accepted by this endpoint)"
        )
    return value


def has_login_credentials() -> bool:
    """True when a PX Mart token is configured locally (login mode)."""
    return _find_token() is not None


def _proxy_url() -> str:
    # Env-present-wins (even empty -> disabled), else bundled constant.
    if PROXY_URL_ENV_VAR in os.environ:
        return os.environ[PROXY_URL_ENV_VAR].strip()
    return (PX_MART_PROXY_URL or "").strip()


def _proxy_endpoint_url() -> str:
    base = _proxy_url().rstrip("/")
    if not base:
        return ""
    if base.endswith(_PROXY_PATH):
        return base
    return base + _PROXY_PATH


def proxy_available() -> bool:
    """True when a worker proxy URL is configured (proxy mode)."""
    return bool(_proxy_url())


def _is_auth_expired(code, message) -> bool:
    if code in (401, 403, "401", "403"):
        return True
    text = "" if message is None else str(message)
    return any(marker in text for marker in _AUTH_EXPIRED_MARKERS)


def _http_status(response_or_exc) -> int | None:
    status = getattr(response_or_exc, "status_code", None)
    if status is None:
        status = getattr(getattr(response_or_exc, "response", None), "status_code", None)
    if isinstance(status, bool) or not isinstance(status, int):
        return None
    return status


def _parse_payload(payload, fetched_at):
    """Validate the shared upstream envelope; return (raw_stores, fetched_at)."""
    if not isinstance(payload, dict) or payload.get("code") != 0:
        code = payload.get("code") if isinstance(payload, dict) else None
        message = payload.get("message") if isinstance(payload, dict) else None
        if _is_auth_expired(code, message):
            raise PxMartAuthExpired(
                f"PX Mart stock query failed: code={code!r} message={message!r}"
            )
        raise PxMartError(
            f"PX Mart stock query failed: code={code!r} message={message!r}"
        )
    result = payload.get("result")
    stores = result.get("store") if isinstance(result, dict) else None
    if not isinstance(stores, list):
        raise PxMartError("PX Mart stock query returned unexpected payload: no store list")
    return [s for s in stores if isinstance(s, dict)], fetched_at


def _fetched_at_now() -> str:
    return datetime.now(_TAIPEI).isoformat(timespec="seconds")


def _fetch_stores_login(session=None, *, timeout: float = 20, token: str | None = None) -> dict:
    """Return the raw upstream payload dict via direct upstream login."""
    resolved = _resolve_token(token)
    http = http_client(session)
    try:
        response = http.get(
            API_URL,
            headers={
                "token": resolved,
                "User-Agent": _USER_AGENT,
                "Accept": "application/json",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        if _http_status(exc) in (401, 403):
            raise PxMartAuthExpired(f"PX Mart stock query failed: {exc}") from exc
        raise PxMartError(f"PX Mart stock query failed: {exc}") from exc

    status = _http_status(response)
    if status in (401, 403):
        message = None
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            message = body.get("message")
        raise PxMartAuthExpired(
            f"PX Mart stock query failed: HTTP {status} message={message!r}"
        )

    try:
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        if _http_status(exc) in (401, 403) or status in (401, 403):
            raise PxMartAuthExpired(f"PX Mart stock query failed: {exc}") from exc
        raise PxMartError(f"PX Mart stock query failed: {exc}") from exc
    except ValueError as exc:
        raise PxMartError(f"PX Mart stock query failed: {exc}") from exc

    return payload


def _fetch_stores_proxy(session=None, *, timeout: float = 20) -> dict:
    """Return the raw upstream payload dict via the worker data proxy.

    The worker holds the PX Mart token server-side and returns the
    upstream payload unchanged, so the same parser/normalizer applies.
    """
    url = _proxy_endpoint_url()
    if not url:
        raise PxMartAuthMissing(
            "PX Mart proxy not configured: set "
            f"{PROXY_URL_ENV_VAR} to the private worker URL"
        )
    try:
        payload = proxy_get_json(url, timeout=timeout, session=session)
    except AdapterError as exc:
        raise PxMartError(f"PX Mart stock query failed via proxy: {exc}") from exc
    return payload


def _fetch_stores(session=None, *, timeout: float = 20, token: str | None = None):
    """Back-compatible ``(raw_stores, fetched_at)`` login fetch (catalog)."""
    return _parse_payload(
        _fetch_stores_login(session, timeout=timeout, token=token),
        _fetched_at_now(),
    )


def _fetch_stores_for_mode(mode, session=None, *, timeout: float = 20, token: str | None = None) -> dict:
    """Raw payload dict for ``mode``; callers share ``_parse_payload``."""
    if mode == "proxy":
        return _fetch_stores_proxy(session, timeout=timeout)
    return _fetch_stores_login(session, timeout=timeout, token=token)


def _as_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _distance_m(latitude, longitude, store_latitude, store_longitude) -> float | None:
    if None in (latitude, longitude, store_latitude, store_longitude):
        return None
    lat1, lon1 = float(latitude), float(longitude)
    lat2, lon2 = float(store_latitude), float(store_longitude)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(6371 * c * 1000, 1)


def _normalize_store(raw: dict, latitude, longitude, fetched_at: str) -> dict:
    # Upstream naming is swapped vs. convention: mapX carries the
    # latitude (22-25.3 in Taiwan) and mapY the longitude (118-122).
    store_latitude = _as_float(raw.get("mapX"))
    store_longitude = _as_float(raw.get("mapY"))
    goods = raw.get("goodsStock")
    counts = raw.get("goodsStockCount")

    categories: list[dict] = []
    total_qty: int | None = None
    stock_source: str | None = None
    updated_at: str | None = None
    if isinstance(goods, dict):
        # This store was queried live.  goodsStockCount is the
        # authoritative per-category total (verified equal to the
        # item sum in captured payloads); fall back to the item sum
        # when it is missing or malformed.
        stock_source = "live"
        updated_at = fetched_at
        counts_dict = counts if isinstance(counts, dict) else {}
        ordered = [c for c in _CATEGORY_ORDER if c in goods]
        ordered += [c for c in goods if c not in _CATEGORY_ORDER]
        total_qty = 0
        for category_code in ordered:
            raw_items = goods.get(category_code)
            products = []
            for item in raw_items or []:
                if not isinstance(item, dict):
                    continue
                qty = _as_float(item.get("quantity"))
                if qty is None or qty <= 0:
                    continue
                products.append(
                    {
                        "code": None,
                        "name": item.get("itemName") or "",
                        "qty": int(qty),
                        # Upstream carries no price/code/image.
                        "price": None,
                        "discounted_price": None,
                        "picture_url": None,
                    }
                )
            if not products:
                continue
            item_qty = sum(p["qty"] for p in products)
            count_qty = _as_float(counts_dict.get(category_code))
            category_qty = int(count_qty) if count_qty is not None else item_qty
            categories.append(
                {
                    "code": category_code,
                    "name": category_code,
                    "qty": category_qty,
                    "subcategories": [
                        {
                            "code": category_code,
                            "name": category_code,
                            "qty": category_qty,
                            "products": products,
                        }
                    ],
                }
            )
            total_qty += category_qty

    return {
        "chain": CHAIN,
        "store_id": str(raw.get("storeNo") or "") or None,
        "name": raw.get("storeName"),
        "address": raw.get("address"),
        "latitude": store_latitude,
        "longitude": store_longitude,
        "distance_m": _distance_m(latitude, longitude, store_latitude, store_longitude),
        "updated_at": updated_at,
        "discount_rate": DISCOUNT_RATE,
        "total_qty": total_qty,
        "categories": categories,
        "stock_source": stock_source,
    }


def _nearby_stock_mode(
    mode,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session=None,
    limit: int | None = None,
    enrich: bool = True,
    token: str | None = None,
) -> list[dict]:
    raw_stores, fetched_at = _parse_payload(
        _fetch_stores_for_mode(mode, session, timeout=timeout, token=token),
        _fetched_at_now(),
    )
    stores = [
        _normalize_store(raw, latitude, longitude, fetched_at) for raw in raw_stores
    ]
    stores = [s for s in stores if (s.get("total_qty") or 0) > 0]
    stores.sort(
        key=lambda s: s["distance_m"] if s.get("distance_m") is not None else float("inf")
    )
    if limit is not None:
        stores = stores[:limit]
    return stores


def _nearby_stock_login(latitude, longitude, *, timeout=20, session=None, limit=None, enrich=True, token=None):
    return _nearby_stock_mode(
        "login", latitude, longitude,
        timeout=timeout, session=session, limit=limit, enrich=enrich, token=token,
    )


def _nearby_stock_proxy(latitude, longitude, *, timeout=20, session=None, limit=None, enrich=True, token=None):
    return _nearby_stock_mode(
        "proxy", latitude, longitude,
        timeout=timeout, session=session, limit=limit, enrich=enrich,
    )


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session=None,
    limit: int | None = None,
    enrich: bool = True,
    token: str | None = None,
) -> list[dict]:
    """Return nearby stores with discounted stock, nearest first.

    One upstream call fetches every store; only stores the upstream
    reports with stock (``total_qty > 0``) are returned, matching the
    other chains' nearby semantics.  ``enrich`` is accepted for the
    adapter contract but there is no price source to enrich from.
    Outside the daily query window every store reports unknown stock,
    so this returns an empty list (a successful, empty result).
    This public entry point keeps login behavior; the mode resolver
    may instead route through the proxy handler (see ``MODE_HANDLERS``).
    """
    return _nearby_stock_login(
        latitude, longitude,
        timeout=timeout, session=session, limit=limit, enrich=enrich, token=token,
    )


def _store_stock_mode(
    mode,
    store_id: str,
    latitude: float | None,
    longitude: float | None,
    *,
    timeout: float = 20,
    session=None,
    token: str | None = None,
) -> dict | None:
    raw_stores, fetched_at = _parse_payload(
        _fetch_stores_for_mode(mode, session, timeout=timeout, token=token),
        _fetched_at_now(),
    )
    for raw in raw_stores:
        if str(raw.get("storeNo") or "") == str(store_id):
            return _normalize_store(raw, latitude, longitude, fetched_at)
    return None


def _store_stock_login(store_id, latitude, longitude, *, timeout=20, session=None, token=None):
    return _store_stock_mode(
        "login", store_id, latitude, longitude,
        timeout=timeout, session=session, token=token,
    )


def _store_stock_proxy(store_id, latitude, longitude, *, timeout=20, session=None, token=None):
    return _store_stock_mode(
        "proxy", store_id, latitude, longitude, timeout=timeout, session=session
    )


def store_stock(
    store_id: str,
    latitude: float | None,
    longitude: float | None,
    *,
    timeout: float = 20,
    session=None,
    token: str | None = None,
) -> dict | None:
    """Return stock for one store by ``storeNo``, or None if unknown.

    A store whose stock the upstream did not report (``goodsStock``
    is null) is returned with unknown stock fields (``total_qty`` /
    ``stock_source`` None), not as a guessed zero.
    This public entry point keeps login behavior.
    """
    return _store_stock_login(
        store_id, latitude, longitude, timeout=timeout, session=session, token=token
    )


def _search_stores_mode(
    mode,
    keyword: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session=None,
    limit: int | None = None,
    token: str | None = None,
) -> SearchResults:
    needle = normalize_name(keyword)
    if not needle:
        return SearchResults([])
    raw_stores, fetched_at = _parse_payload(
        _fetch_stores_for_mode(mode, session, timeout=timeout, token=token),
        _fetched_at_now(),
    )
    hits = []
    for raw in raw_stores:
        store = _normalize_store(raw, latitude, longitude, fetched_at)
        if needle in normalize_name(store.get("name") or "") or needle in normalize_name(
            store.get("address") or ""
        ):
            hits.append(store)
    hits.sort(
        key=lambda s: s["distance_m"] if s.get("distance_m") is not None else float("inf")
    )
    if limit is not None:
        hits = hits[:limit]
    # Match the other chains' search shape exactly: directory fields
    # first, then the merged stock fields in the same key order.
    _search_order = (
        "store_id", "name", "address", "latitude", "longitude", "chain",
        "distance_m", "total_qty", "categories", "discount_rate",
        "stock_source", "updated_at",
    )
    return SearchResults([{k: hit.get(k) for k in _search_order} for hit in hits])


def _search_stores_login(keyword, latitude, longitude, *, timeout=20, session=None, limit=None, token=None):
    return _search_stores_mode(
        "login", keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit, token=token,
    )


def _search_stores_proxy(keyword, latitude, longitude, *, timeout=20, session=None, limit=None, token=None):
    return _search_stores_mode(
        "proxy", keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit,
    )


def search_stores(
    keyword: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session=None,
    limit: int | None = None,
    token: str | None = None,
) -> SearchResults:
    """Nationwide keyword search over the same single upstream payload.

    The one nationwide response is both the store directory and the
    stock snapshot, so hits keep their live stock fields (or unknown
    fields when the upstream reported none) with no extra merge call.
    This public entry point keeps login behavior.
    """
    return _search_stores_login(
        keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit, token=token,
    )


MODE_HANDLERS = {
    "login": {
        "nearby": _nearby_stock_login,
        "store": _store_stock_login,
        "search": _search_stores_login,
    },
    "proxy": {
        "nearby": _nearby_stock_proxy,
        "store": _store_stock_proxy,
        "search": _search_stores_proxy,
    },
}
