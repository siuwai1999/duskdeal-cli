"""Live i珍食 stock queries for 7-ELEVEN Taiwan.

Upstream: OPENPOINT LoveFood API on ``lovefood.openpoint.com.tw``
(``Search/FrontendStoreItemStock/GetNearbyStoreList`` and
``GetStoreDetail``).  Two modes share one transport boundary
(:func:`_post_live`): ``login`` calls the upstream directly with an
access token obtained via the ``v1/auth/exchange`` (+
``v1/auth/refresh``) flow in
:mod:`adapters.seven_eleven_tw.auth`, matching the official LoveFood
web frontend; ``proxy`` POSTs the same body/params to the private
worker data proxy (``/proxy/711/<endpoint>``), which injects its own
token worker-side and returns the upstream JSON unchanged — no
client token ever reaches the worker, and the retired token broker
is gone. This module never calls Friendly-Cat's Cloudflare Worker
proxy (``proxy.friendlycat.app``), and there is no static catalog
fallback: without usable login credentials or proxy (see
``auth.py``) queries raise instead of fabricating stock-free store
listings. Product prices are filled in from 7-ELEVEN's official
freshfoods feed directly (see
``adapters.seven_eleven_tw.catalog``).
"""

from __future__ import annotations

import inspect
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from adapters import cache as disk_cache
from adapters.base import AdapterError, SearchResults
from adapters.http_client import http_client
from adapters.proxy_client import proxy_post_json
from adapters.seven_eleven_tw import auth, catalog as seven_catalog

# Direct upstream LoveFood API (no CF Worker in between).
UPSTREAM_BASE_URL = "https://lovefood.openpoint.com.tw/LoveFood/api"
NEARBY_STORE_LIST_PATH = "Search/FrontendStoreItemStock/GetNearbyStoreList"
STORE_DETAIL_PATH = "Search/FrontendStoreItemStock/GetStoreDetail"
STORE_BY_ADDRESS_PATH = "Master/FrontendStore/GetStoreByAddress"
TAIPEI = ZoneInfo("Asia/Taipei")

DEFAULT_TIMEOUT = 20
# Optional enrichment (address fill-in, store-existence probe) runs
# under this deadline per request; core stock queries keep
# DEFAULT_TIMEOUT.  A slow enrichment lookup abandons its field
# instead of stalling the whole command.
_ENRICH_TIMEOUT = 5.0
_STORE_INFO_DISK_TTL = 30 * 24 * 3600.0  # store address/coords barely change
_STORE_INFO_NAMESPACE = "seven-store-info"
# i珍食 discount is time-based, not a constant: 65折 10:00-17:00 and
# 20:00-03:00, 8折 19:00-19:59 (Asia/Taipei), no window otherwise.
# See catalog.current_discount_rate.

CHAIN = "seven-eleven-tw"
DISPLAY_NAME = "7-ELEVEN"
# No proxy URL constant here: the single source of truth is
# ``auth.get_proxy_url()`` / ``auth.SEVEN_ELEVEN_PROXY_URL`` (env
# ``DUSKDEAL_711_PROXY_URL`` when present — empty disables — then
# mall.env, then the bundled auth constant default).
# Store lookup without coordinates falls back to Taipei City Hall
# (see store_with_warnings below).
DEFAULT_COORDINATES = (25.033, 121.565)

# Same browser-like headers the Worker forwards / uses for its token call.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "application/json",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Content-Type": "application/json",
}


class SevenElevenError(AdapterError):
    """The 7-ELEVEN upstream API failed or returned unexpected data."""


class SevenElevenAuthMissing(auth.SevenElevenAuthMissing, SevenElevenError):
    """No local 7-ELEVEN login credentials are configured."""


class SevenElevenAuthExpired(auth.SevenElevenAuthExpired, SevenElevenError):
    """Configured 7-ELEVEN login credentials are no longer accepted."""


def has_login_credentials() -> bool:
    """True when a local token source is configured (login mode)."""
    return auth.has_login_credentials()


def _proxy_base_url() -> str:
    # Delegates to auth (single source of truth); see auth.get_proxy_url.
    return auth.get_proxy_url() or ""


def proxy_available() -> bool:
    """True when a data-proxy worker URL is configured (proxy mode).

    Delegates to :func:`adapters.seven_eleven_tw.auth.proxy_available`
    so doctor/resolver agree: true iff ``auth.get_proxy_url()`` is
    non-empty.
    """
    return auth.proxy_available()


def has_live_credentials() -> bool:
    """True when either login credentials or the data proxy is usable."""
    return has_login_credentials() or proxy_available()


def credential_status() -> dict:
    """Per-source configuration status for ``doctor`` (see ``auth``)."""
    return auth.credential_status()


def _accepts_kw(fn, name: str) -> bool:
    """True when ``fn`` can be called with keyword ``name``."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return True
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def get_access_token() -> str:
    """Re-exported for backwards compatibility; see ``auth`` module."""
    return auth.get_access_token()


def _require_live_credentials() -> None:
    if not has_live_credentials():
        raise SevenElevenAuthMissing(
            "7-ELEVEN live API credentials not configured: set local "
            "7-ELEVEN credentials (DUSKDEAL_711_MALL_KEY/MID/GID or "
            "member/refresh/access token), or set "
            "DUSKDEAL_711_PROXY_URL to your deployed worker origin "
            "(proxy mode); there is no static catalog fallback"
        )


# ---------------------------------------------------------------------------
# Public queries
# ---------------------------------------------------------------------------


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    limit: int | None = None,
    enrich: bool = True,
) -> list[dict]:
    """Return nearby stores with their near-expiry stock, nearest first.

    Live LoveFood API only; raises :class:`SevenElevenError` when no
    live credentials are configured or the call fails.  ``limit``
    slices to the nearest stores before address/price enrichment.
    ``enrich=False`` returns bare summaries (no per-store address
    fill-in, no price lookups) for callers that merge/slice across
    chains first and enrich only the final selection.
    """
    _require_live_credentials()
    http = http_client(session)
    # Signature-aware so doubles with the older _nearby_stock_live
    # shape (no ``enrich`` parameter) keep working.
    kwargs: dict = {"limit": limit}
    try:
        params = inspect.signature(_nearby_stock_live).parameters
    except (TypeError, ValueError):  # pragma: no cover - defensive
        params = {}
    if "enrich" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        kwargs["enrich"] = enrich
    if "filter_zero" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        # Nearby semantics (both chains): only stores with discounted
        # stock are listed, so zero-stock stores never consume a
        # --limit slot.  Search summaries pass filter_zero=False and
        # keep zero stores for the merge (total_qty 0 semantics).
        kwargs["filter_zero"] = True
    if _accepts_kw(_nearby_stock_live, "mode"):
        kwargs["mode"] = "login"
    return _nearby_stock_live(latitude, longitude, http, timeout, **kwargs)


def store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> dict | None:
    """Return near-expiry stock for one store by store number (live only)."""
    _require_live_credentials()
    http = http_client(session)
    kwargs: dict = {}
    if _accepts_kw(_store_stock_live, "mode"):
        kwargs["mode"] = "login"
    return _store_stock_live(store_id, latitude, longitude, http, timeout, **kwargs)


def stores_by_keyword(
    keyword: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    mode: str = "login",
) -> list[dict]:
    """Search stores by name/address keyword via the official LoveFood API.

    The keyword goes as a query parameter (matching the web
    frontend); the POST body is empty.  Returns catalog-normalized
    store dicts.  Raises :class:`SevenElevenError` on failure;
    callers that need fail-soft behavior should catch it.
    """
    _require_live_credentials()
    http = http_client(session)
    payload = _call_post_live(
        STORE_BY_ADDRESS_PATH,
        {},
        http,
        timeout,
        params={"keyword": keyword},
        mode=mode,
    )
    element = payload.get("element")
    if not isinstance(element, list):
        raise SevenElevenError(
            "7-ELEVEN store search response did not contain a store list"
        )
    return [
        {
            "store_id": str(item.get("StoreNo") or ""),
            "name": item.get("StoreName") or item.get("StoreShortName"),
            "address": item.get("Address"),
            "latitude": _as_number(item.get("Latitude")),
            "longitude": _as_number(item.get("Longitude")),
            "chain": CHAIN,
        }
        for item in element
        if isinstance(item, dict)
    ]


# ---------------------------------------------------------------------------
# Adapter hooks (see adapters.base.Adapter)
# ---------------------------------------------------------------------------


def store_with_warnings(
    store_id: str,
    latitude: float | None,
    longitude: float | None,
) -> tuple[dict | None, list[str]]:
    """One store's stock plus warnings.

    Coordinates default to Taipei City Hall when omitted.  Raises
    :class:`SevenElevenError` on upstream failure (including when no
    live credentials are configured).
    """
    warnings: list[str] = []
    if latitude is None or longitude is None:
        latitude, longitude = DEFAULT_COORDINATES
        warnings.append("7-ELEVEN: using default Taipei coordinates for store lookup")

    try:
        store = store_stock(store_id, latitude, longitude)
    except SevenElevenError:
        raise
    except Exception as exc:  # pragma: no cover - defensive
        raise SevenElevenError(str(exc)) from exc

    return store, warnings


# Hits within this distance of the reference point get live stock
# merged in (one nearby query); farther hits keep directory fields
# with null stock fields instead of paying for a stock lookup.
_SEARCH_MERGE_RADIUS_M = 3000.0


def _search_stores_mode(
    mode: str,
    keyword: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Nationwide keyword search with live stock merged near the reference.

    Store matching runs over the official store-by-address API, so a
    keyword can hit stores anywhere in Taiwan.  Hits are sorted by
    distance and sliced to ``limit`` *before* any stock is merged, so
    discarded hits cost no enrichment.  The nearby-stock summary runs
    concurrently with the directory search (they are independent);
    only surviving near hits merge its fields, and only merged hits
    are price-enriched.  Farther hits carry the stock fields as
    ``None``/``[]`` rather than guessed zeros.  Raises
    :class:`SevenElevenError` when the store search itself fails.
    """
    http = http_client(session)

    # Nearby summary in a daemon thread: independent of the directory
    # search, and discarded without joining when no hit needs it (a
    # pool worker would still be joined at interpreter exit).
    summary_box: dict = {}

    def fetch_summary() -> None:
        # fill_info=False: hits already carry address/coords from the
        # store search; nearby summaries only add stock fields.
        # enrich=False: no address fill-in or price lookups for stores
        # that may be sliced away below.  (Signature-aware so test
        # doubles with the older _nearby_stock_live shape keep working.)
        kwargs: dict = {"fill_info": False}
        try:
            params = inspect.signature(_nearby_stock_live).parameters
        except (TypeError, ValueError):  # pragma: no cover - defensive
            params = {}
        if "enrich" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            kwargs["enrich"] = False
        if _accepts_kw(_nearby_stock_live, "mode"):
            kwargs["mode"] = mode
        try:
            summary_box["result"] = _nearby_stock_live(
                latitude, longitude, http, timeout, **kwargs
            )
        except BaseException as exc:  # merged stock is fail-soft
            summary_box["error"] = exc

    summary_thread = threading.Thread(target=fetch_summary, daemon=True)
    summary_thread.start()
    hits = stores_by_keyword(keyword, timeout=timeout, session=http, mode=mode)
    if not hits:
        return SearchResults([])

    for hit in hits:
        hit["distance_m"] = _distance_m(
            latitude, longitude, hit.get("latitude"), hit.get("longitude")
        )
    hits.sort(
        key=lambda h: h["distance_m"] if h.get("distance_m") is not None else float("inf")
    )
    if limit is not None:
        hits = hits[:limit]

    stock_by_id: dict[str, dict] = {}
    near = [
        hit
        for hit in hits
        if hit.get("distance_m") is not None and hit["distance_m"] <= _SEARCH_MERGE_RADIUS_M
    ]
    warnings: list[str] = []
    merge_succeeded = False
    if near:
        summary_thread.join()
        if "error" in summary_box:
            # Directory hits are still returned, but the failed merge
            # must be visible — null stock fields alone look exactly
            # like far-away hits that were never queried.
            warnings.append(
                f"{DISPLAY_NAME}: nearby stock merge failed: {summary_box['error']}"
            )
            nearby = []
        else:
            merge_succeeded = True
            nearby = summary_box.get("result") or []
        stock_by_id = {store["store_id"]: store for store in nearby}

    rate = seven_catalog.current_discount_rate()
    merged: list[dict] = []
    for hit in hits:
        match = stock_by_id.get(hit["store_id"])
        if match is not None:
            for field in (
                "total_qty", "categories", "discount_rate",
                "stock_source", "updated_at",
            ):
                hit[field] = match.get(field)
            if match.get("distance_m") is not None:
                hit["distance_m"] = match["distance_m"]
            merged.append(hit)
        else:
            hit["total_qty"] = None
            hit["categories"] = []
            hit["discount_rate"] = rate
            hit["stock_source"] = None
            hit["updated_at"] = None
    # Near hits absent from the nearby list (its upstream list may
    # truncate, so absence is ambiguous) are resolved per store via
    # GetStoreDetail; only when the summary merge itself succeeded.
    if merge_succeeded:
        targets = [
            hit for hit in near if hit.get("store_id") not in stock_by_id
        ]
        if targets:
            detail_timeout = (
                min(timeout, _ENRICH_TIMEOUT) if timeout else _ENRICH_TIMEOUT
            )
            if mode == "login":
                try:
                    auth.get_access_token(http, timeout=detail_timeout)
                except Exception:
                    pass

            def fetch_detail(hit):
                try:
                    lat = latitude
                    if lat is None:
                        lat = hit.get("latitude")
                    if lat is None:
                        lat = DEFAULT_COORDINATES[0]
                    lng = longitude
                    if lng is None:
                        lng = hit.get("longitude")
                    if lng is None:
                        lng = DEFAULT_COORDINATES[1]
                    detail = _detail_store(
                        hit.get("store_id"), lat, lng, http, detail_timeout,
                        mode=mode,
                    )
                except Exception as exc:
                    return hit, None, exc
                return hit, detail, None

            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                for hit, detail, exc in pool.map(fetch_detail, targets):
                    if detail is None:
                        warnings.append(
                            f"{DISPLAY_NAME}: stock lookup failed for near "
                            f"search hit {hit.get('store_id')}: "
                            f"{exc or 'store detail did not match requested store'}"
                        )
                        continue
                    for field in (
                        "total_qty", "categories", "discount_rate",
                        "stock_source", "updated_at",
                    ):
                        hit[field] = detail.get(field)
                    if hit.get("total_qty") == 0:
                        hit["categories"] = []
                    merged.append(hit)
    # Product-name detail backfill + prices only for hits that
    # survived slicing and actually merged (far hits untouched).
    _fill_store_products(merged, latitude, longitude, http, timeout, mode=mode)
    _enrich_store_prices(merged, http)
    return SearchResults(hits, warnings=warnings)


def search_stores(
    keyword: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Public search entry point; keeps login-mode behavior."""
    return _search_stores_mode(
        "login", keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit,
    )


# ---------------------------------------------------------------------------
# Live upstream calls (direct, no CF Worker)
# ---------------------------------------------------------------------------


def _classified_auth_error(exc: BaseException) -> SevenElevenError:
    """Map an auth-layer error to the stock-level error taxonomy."""
    text = auth._redact_token_params(str(exc))
    if isinstance(exc, auth.SevenElevenAuthMissing):
        return SevenElevenAuthMissing(text)
    if isinstance(exc, auth.SevenElevenAuthExpired):
        return SevenElevenAuthExpired(text)
    return SevenElevenError(text)


def _validate_live_payload(payload) -> dict:
    if not isinstance(payload, dict):
        raise SevenElevenError("7-ELEVEN stock response was not an object")
    if payload.get("isSuccess") is False:
        raise SevenElevenError(
            str(payload.get("message") or "7-ELEVEN stock query was rejected")
        )
    return payload


def _call_post_live(path, body, http, timeout, params=None, mode="login") -> dict:
    """Call ``_post_live``; omit ``mode`` for older test doubles."""
    kwargs: dict = {}
    if _accepts_kw(_post_live, "mode"):
        kwargs["mode"] = mode
    return _post_live(path, body, http, timeout, params=params, **kwargs)


def _post_live(
    path: str,
    body: dict,
    http,
    timeout: float,
    params: dict | None = None,
    mode: str = "login",
) -> dict:
    """POST to the LoveFood API via the transport selected by ``mode``.

    ``login``: direct upstream call with a Bearer token from the
    exchange/refresh flow.  On 401 the token is renewed once via
    ``v1/auth/refresh``; if that fails, a fresh exchange is performed
    and the call retried once more (mirroring the official web
    frontend).  Missing credentials raise
    :class:`SevenElevenAuthMissing`; a still-401 retry raises
    :class:`SevenElevenAuthExpired`, letting the mode resolver fall
    back to proxy.

    ``proxy``: same body/params POSTed to
    ``{auth.get_proxy_url()}/proxy/711/<endpoint>`` via
    :func:`adapters.proxy_client.proxy_post_json`; no client token
    is sent.  Proxy failures (including non-JSON) raise plain
    :class:`SevenElevenError` so the resolver does not fall through.

    ``params`` are extra query parameters (merged with ``token`` in
    login mode).
    """
    if mode == "proxy":
        base = _proxy_base_url()
        if not base:
            raise SevenElevenAuthMissing(
                "7-ELEVEN data proxy not configured: set "
                f"{auth._PROXY_URL_ENV_VAR} to your deployed worker origin"
            )
        endpoint = path.rsplit("/", 1)[-1]
        try:
            payload = proxy_post_json(
                f"{base}/proxy/711/{endpoint}",
                body,
                params=params,
                timeout=timeout,
                session=http,
            )
        except AdapterError as exc:
            raise SevenElevenError(
                f"7-ELEVEN stock query failed via proxy: "
                f"{auth._redact_token_params(exc)}"
            ) from exc
        return _validate_live_payload(payload)

    try:
        token = auth.get_access_token(http, timeout=timeout)
    except auth.SevenElevenAuthError as exc:
        raise _classified_auth_error(exc) from exc

    def do_post(access_token: str):
        try:
            return http.post(
                f"{UPSTREAM_BASE_URL}/{path}",
                params={"token": access_token, **(params or {})},
                json=body,
                headers={**_HEADERS, "Authorization": f"Bearer {access_token}"},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            # ``requests`` exception text embeds the full URL, including
            # ``?token=<access token>`` — redact before surfacing.
            raise SevenElevenError(
                f"7-ELEVEN stock query failed: "
                f"{auth._redact_token_params(exc)}"
            ) from exc

    response = do_post(token)

    if response.status_code == 401:
        try:
            token = auth.refresh_access_token(http, timeout=timeout)
        except auth.SevenElevenAuthError:
            try:
                token = auth.get_access_token(
                    http, timeout=timeout, force_refresh=True
                )
            except auth.SevenElevenAuthError as exc:
                raise _classified_auth_error(exc) from exc
        response = do_post(token)

    if response.status_code == 401:
        raise SevenElevenAuthExpired(
            "7-ELEVEN stock query failed (401 after token refresh)"
        )

    if not response.ok:
        raise SevenElevenError(
            f"7-ELEVEN stock query failed ({response.status_code})"
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise SevenElevenError(
            "7-ELEVEN stock response was not valid JSON"
        ) from exc

    return _validate_live_payload(payload)


def _disk_store_info(store_id) -> dict | None:
    """Fresh on-disk store info by store number (30d TTL), or None."""
    payload = disk_cache.read_fresh(
        str(store_id), _STORE_INFO_NAMESPACE, ttl=_STORE_INFO_DISK_TTL
    )
    if isinstance(payload, dict) and payload.get("store_id") == str(store_id):
        return dict(payload)
    return None


def _cache_store_info(match: dict | None) -> None:
    if match and match.get("store_id") and match.get("address") is not None:
        disk_cache.write_entry(
            str(match["store_id"]), _STORE_INFO_NAMESPACE, dict(match)
        )


def cached_store_by_id(store_id, http, timeout: float = _ENRICH_TIMEOUT, mode: str = "login") -> dict | None:
    """Store directory entry by number: disk cache first, live API second.

    The live fallback queries ``GetStoreByAddress`` with the given
    (enrichment) timeout and persists any match for 30 days.
    """
    hit = _disk_store_info(store_id)
    if hit is not None:
        return hit
    found = stores_by_keyword(str(store_id), timeout=timeout, session=http, mode=mode)
    match = next(
        (dict(s) for s in found if s.get("store_id") == str(store_id)), None
    )
    _cache_store_info(match)
    return match


def _fill_store_info(stores: list[dict], latitude, longitude, http, timeout, mode: str = "login") -> None:
    """Fill address/coords from the official online store search, fail-soft.

    Stock payloads carry only StoreNo/StoreName/Distance/RemainingQty/
    IsOperateTime/CategoryStockItems.  Address + coordinates come from
    ``GetStoreByAddress`` queried by store number (one call per store
    missing them, run concurrently) — or from the 30-day on-disk cache
    keyed by store number, which makes warm runs free.  Lookups run
    under the short enrichment deadline; any failure leaves the
    ``None`` values untouched.
    """
    enrich_timeout = min(timeout, _ENRICH_TIMEOUT) if timeout else _ENRICH_TIMEOUT

    def apply(store, match) -> None:
        if match is None:
            return
        for field in ("address", "latitude", "longitude"):
            if store.get(field) is None and match.get(field) is not None:
                store[field] = match[field]

    missing = [
        store
        for store in stores
        if store.get("address") is None
        or store.get("latitude") is None
        or store.get("longitude") is None
    ]
    to_fetch = []
    for store in missing:
        hit = _disk_store_info(store.get("store_id"))
        if hit is not None:
            apply(store, hit)
        elif store.get("store_id"):
            to_fetch.append(store)
    if to_fetch:
        if mode == "login":
            # Warm the token cache in the main thread first so concurrent
            # lookups never race a token exchange/refresh.
            try:
                auth.get_access_token(http, timeout=enrich_timeout)
            except Exception:
                pass

        def fetch(store):
            try:
                match = cached_store_by_id(
                    store["store_id"], http, timeout=enrich_timeout, mode=mode
                )
            except Exception:
                return store, None
            return store, match

        with ThreadPoolExecutor(max_workers=min(16, len(to_fetch))) as pool:
            for store, match in pool.map(fetch, to_fetch):
                apply(store, match)

    for store in stores:
        if store.get("distance_m") is None and store.get("latitude") is not None:
            store["distance_m"] = _distance_m(
                latitude, longitude, store.get("latitude"), store.get("longitude")
            )


def _needs_product_detail(store: dict) -> bool:
    """True when a summary category has stock but no product names."""
    for category in store.get("categories") or []:
        if not isinstance(category, dict):
            continue
        for subcategory in category.get("subcategories") or []:
            if not isinstance(subcategory, dict):
                continue
            if (subcategory.get("qty") or 0) > 0 and not subcategory.get("products"):
                return True
    return False


def _detail_store(store_id, latitude, longitude, http, timeout, mode: str = "login") -> dict | None:
    """Normalized store from GetStoreDetail, or None unless StoreNo matches."""
    payload = _call_post_live(
        STORE_DETAIL_PATH,
        {
            "StoreNo": store_id,
            "CurrentLocation": {"Latitude": latitude, "Longitude": longitude},
        },
        http,
        timeout,
        mode=mode,
    )
    element = payload.get("element") or {}
    item = element.get("StoreStockItem") if isinstance(element, dict) else None
    if not isinstance(item, dict):
        return None
    if str(item.get("StoreNo") or "") != str(store_id):
        return None
    return _normalize_live_store(
        item, latitude, longitude, seven_catalog.current_discount_rate()
    )


def _detail_categories(store_id, latitude, longitude, http, timeout, mode: str = "login"):
    """Normalized categories from GetStoreDetail, or None on any mismatch."""
    store = _detail_store(store_id, latitude, longitude, http, timeout, mode=mode)
    return store["categories"] if store else None


def _fill_store_products(stores, latitude, longitude, http, timeout, mode: str = "login") -> None:
    """Backfill product names from GetStoreDetail, fail-soft per store.

    ``GetNearbyStoreList`` summaries carry no ItemList, so stores with
    stocked-but-nameless categories pay one detail call each (run
    concurrently, max 8 workers). Only ``categories`` is replaced, and
    only when the detail response actually contains a product — the
    summary ``total_qty``/distance/name/address stay authoritative.
    """
    targets = [
        store
        for store in stores
        if store.get("store_id") and _needs_product_detail(store)
    ]
    if not targets:
        return
    detail_timeout = min(timeout, _ENRICH_TIMEOUT) if timeout else _ENRICH_TIMEOUT
    if mode == "login":
        # Warm the token cache in the main thread first so concurrent
        # detail lookups never race a token exchange/refresh.
        try:
            auth.get_access_token(http, timeout=detail_timeout)
        except Exception:
            pass

    def fetch(store):
        try:
            lat = latitude
            if lat is None:
                lat = store.get("latitude")
            if lat is None:
                lat = DEFAULT_COORDINATES[0]
            lng = longitude
            if lng is None:
                lng = store.get("longitude")
            if lng is None:
                lng = DEFAULT_COORDINATES[1]
            categories = _detail_categories(
                store["store_id"], lat, lng, http, detail_timeout, mode=mode
            )
        except Exception:
            return store, None
        return store, categories

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        for store, categories in pool.map(fetch, targets):
            if not categories:
                continue
            has_product = any(
                product
                for category in categories
                for subcategory in category.get("subcategories") or []
                for product in subcategory.get("products") or []
            )
            if has_product:
                store["categories"] = categories


def _enrich_store_prices(stores: list[dict], http) -> None:
    """Best-effort direct price lookup; never fails the stock query."""
    products = [
        product
        for store in stores
        for category in store["categories"]
        for subcategory in category["subcategories"]
        for product in subcategory["products"]
    ]
    if not products:
        return
    try:
        seven_catalog.enrich_products(products, session=http)
    except Exception:  # pragma: no cover - enrich_products already fails soft
        pass


def _auto_enrich_mode() -> str:
    """Mode for ``enrich_stores`` when the caller passes none.

    The generic ``Adapter.enrich_stores`` hook carries no mode, so
    auto-select: login when local credentials are usable, otherwise
    proxy when available (instead of paying a doomed login attempt
    per store in proxy-only deployments).  Falls back to ``"login"``
    when neither is available; enrichment is fail-soft either way.
    """
    if has_login_credentials():
        return "login"
    if proxy_available():
        return "proxy"
    return "login"


def enrich_stores(
    stores: list[dict],
    latitude: float | None = None,
    longitude: float | None = None,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    mode: str | None = None,
) -> None:
    """Fill address/coords + prices on already-fetched summaries, in place.

    The second phase of the CLI's two-stage nearby flow: summaries are
    merged and sliced first, then only the selected stores pay for the
    per-store ``GetStoreByAddress`` and freshfoods price lookups.
    Fail-soft like the inline enrichment it replaces.

    ``mode=None`` (the generic Adapter hook) auto-selects via
    :func:`_auto_enrich_mode`; explicit modes are used unchanged.
    """
    if not stores:
        return
    if mode is None:
        mode = _auto_enrich_mode()
    http = http_client(session)
    _fill_store_info(stores, latitude, longitude, http, timeout, mode=mode)
    _fill_store_products(stores, latitude, longitude, http, timeout, mode=mode)
    _enrich_store_prices(stores, http)


def _prime_price_index(http) -> threading.Thread:
    """Start loading the freshfoods price index in a daemon thread.

    The index load is independent of the stock detail call, so it runs
    concurrently with it; callers ``join()`` the thread right before
    price enrichment to collect the result from the in-process cache.
    """
    def load() -> None:
        try:
            seven_catalog._load_price_index(http)
        except Exception:  # pragma: no cover - fail-soft enrichment
            pass

    thread = threading.Thread(target=load, daemon=True)
    thread.start()
    return thread


def _nearby_stock_live(
    latitude,
    longitude,
    http,
    timeout,
    limit: int | None = None,
    fill_info: bool = True,
    enrich: bool = True,
    filter_zero: bool = False,
    mode: str = "login",
) -> list[dict]:
    # Price-index load is independent of the stock call: start it now,
    # collect it at enrichment time below.
    prime = _prime_price_index(http) if enrich else None
    location = {"Latitude": latitude, "Longitude": longitude}
    payload = _call_post_live(
        NEARBY_STORE_LIST_PATH,
        {"CurrentLocation": location, "SearchLocation": location},
        http,
        timeout,
        mode=mode,
    )
    element = payload.get("element") or {}
    items = element.get("StoreStockItemList") if isinstance(element, dict) else None
    if not isinstance(items, list):
        raise SevenElevenError(
            "7-ELEVEN nearby response did not contain StoreStockItemList"
        )

    discount_rate = seven_catalog.current_discount_rate()
    stores = [
        _normalize_live_store(item, latitude, longitude, discount_rate)
        for item in items
        if isinstance(item, dict)
    ]
    stores.sort(
        key=lambda s: s["distance_m"] if s["distance_m"] is not None else float("inf")
    )
    if filter_zero:
        stores = [s for s in stores if (s.get("total_qty") or 0) > 0]
    if limit is not None:
        stores = stores[:limit]
    if enrich and fill_info:
        _fill_store_info(stores, latitude, longitude, http, timeout, mode=mode)
        stores.sort(
            key=lambda s: s["distance_m"] if s["distance_m"] is not None else float("inf")
        )
    if enrich:
        _fill_store_products(stores, latitude, longitude, http, timeout, mode=mode)
        if prime is not None:
            prime.join()
        _enrich_store_prices(stores, http)
    return stores


def _store_exists(store_id, http, timeout, mode: str = "login") -> bool | None:
    """True/False whether the store number exists; None when unknown
    (the existence check itself failed, so callers keep the original
    upstream error instead of masking it as not-found)."""
    try:
        # Supplementary probe: disk cache first, short enrichment deadline.
        match = cached_store_by_id(
            str(store_id), http, timeout=min(timeout, _ENRICH_TIMEOUT), mode=mode
        )
    except Exception:
        return None
    return match is not None


def _store_stock_live(store_id, latitude, longitude, http, timeout, mode: str = "login") -> dict | None:
    # Fetch the price index concurrently with the detail call below.
    prime = _prime_price_index(http)
    try:
        payload = _call_post_live(
            STORE_DETAIL_PATH,
            {
                "StoreNo": store_id,
                "CurrentLocation": {"Latitude": latitude, "Longitude": longitude},
            },
            http,
            timeout,
            mode=mode,
        )
    except SevenElevenError:
        # A nonexistent store number fails upstream with a generic
        # message; distinguish it so callers get store_not_found.
        # Auth errors keep propagating: the existence probe fails soft
        # to "unknown" then, so the original error surfaces.
        if _store_exists(store_id, http, timeout, mode=mode) is False:
            return None
        raise
    element = payload.get("element") or {}
    item = element.get("StoreStockItem") if isinstance(element, dict) else None
    if not isinstance(item, dict):
        if _store_exists(store_id, http, timeout, mode=mode) is False:
            return None
        raise SevenElevenError(
            "7-ELEVEN store detail response did not contain StoreStockItem"
        )

    store = _normalize_live_store(
        item, latitude, longitude, seven_catalog.current_discount_rate()
    )
    # GetStoreDetail must be for the store that was asked about.
    if store["store_id"] != store_id:
        raise SevenElevenError(
            f"7-ELEVEN store detail returned store {store['store_id']}, expected {store_id}"
        )
    _fill_store_info([store], latitude, longitude, http, timeout, mode=mode)
    prime.join()
    _enrich_store_prices([store], http)
    return store


def _normalize_live_store(item: dict, latitude, longitude, discount_rate) -> dict:
    """Normalize a LoveFood StoreStockItem to the CLI store schema.

    The store-level ``RemainingQty`` is authoritative for ``total_qty``
    (category/item counts are not summed into it), matching how
    Friendly-Cat's frontend reads these responses.  The stock
    payloads carry no address/coords/timestamp at all; those
    are filled in afterwards by ``_fill_store_info`` (official
    online sources) and ``updated_at`` is the retrieval time.
    """
    store_id = str(item.get("StoreNo") or "")
    categories = _normalize_live_categories(item.get("CategoryStockItems"))

    store_latitude = _as_number(item.get("Latitude", item.get("latitude")))
    store_longitude = _as_number(item.get("Longitude", item.get("longitude")))

    distance_m = _as_number(item.get("Distance"))
    if distance_m is None:
        distance_m = _distance_m(latitude, longitude, store_latitude, store_longitude)
    elif distance_m is not None:
        distance_m = round(distance_m, 1)

    total_qty = _as_number(item.get("RemainingQty"))
    if total_qty is None:
        total_qty = sum(cat["qty"] for cat in categories)

    return {
        "chain": CHAIN,
        "store_id": store_id,
        "name": item.get("StoreName") or item.get("StoreShortName"),
        "address": item.get("Address") or item.get("address"),
        "latitude": store_latitude,
        "longitude": store_longitude,
        "distance_m": distance_m,
        # Stock payloads carry no timestamp; report retrieval time
        # (Asia/Taipei) as the as-of time of this live snapshot.
        "updated_at": datetime.now(TAIPEI).isoformat(timespec="seconds"),
        "discount_rate": discount_rate,
        "total_qty": int(total_qty),
        "categories": categories,
        "stock_source": "live",
    }


def _normalize_live_categories(raw_categories) -> list[dict]:
    if not isinstance(raw_categories, list):
        return []

    categories = []
    for raw_category in raw_categories:
        if not isinstance(raw_category, dict):
            continue
        code = str(raw_category.get("NodeID") or "")
        name = raw_category.get("Name") or ""

        products = []
        for raw_product in raw_category.get("ItemList") or []:
            if not isinstance(raw_product, dict):
                continue
            qty = _as_number(raw_product.get("RemainingQty"))
            if qty is None or qty <= 0:
                continue
            raw_code = (
                raw_product.get("ItemNo")
                or raw_product.get("ItemCode")
                or raw_product.get("code")
            )
            raw_price = _as_number(raw_product.get("Price"))
            price = None
            if raw_price is not None and raw_price > 0:
                price = int(raw_price) if float(raw_price).is_integer() else raw_price
            products.append(
                {
                    "code": str(raw_code) if raw_code else None,
                    "name": raw_product.get("ItemName") or "",
                    "qty": int(qty),
                    # Upstream Price/ItemImageUrl are primary; catalog.
                    # enrich_products fills only missing price/picture
                    # from the freshfoods feed and derives
                    # discounted_price from the final price.
                    "price": price,
                    "discounted_price": None,
                    "picture_url": raw_product.get("ItemImageUrl") or None,
                }
            )
        # GetNearbyStoreList categories carry no ItemList (summary only:
        # NodeID/Name/RemainingQty); keep them with empty products rather
        # than dropping the category entirely. GetStoreDetail populates
        # ItemList with the actual products; nearby enrichment now
        # backfills it via _fill_store_products (fail-soft).
        category_qty = _as_number(raw_category.get("RemainingQty"))
        if category_qty is None:
            category_qty = sum(p["qty"] for p in products)

        categories.append(
            {
                "code": code,
                "name": name,
                "qty": int(category_qty),
                "subcategories": [
                    {
                        "code": code,
                        "name": name,
                        "qty": int(category_qty),
                        "products": products,
                    }
                ],
            }
        )
    return categories


# ---------------------------------------------------------------------------
# Mode handlers (see adapters.base.MODE_HANDLERS contract)
# ---------------------------------------------------------------------------


def _nearby_stock_login(latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None, limit=None, enrich=True):
    return nearby_stock(
        latitude, longitude,
        timeout=timeout, session=session, limit=limit, enrich=enrich,
    )


def _nearby_stock_proxy(latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None, limit=None, enrich=True):
    return _nearby_stock_live(
        latitude, longitude, http_client(session), timeout,
        limit=limit, enrich=enrich, filter_zero=True, mode="proxy",
    )


def _store_stock_login(store_id, latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None):
    return store_stock(
        store_id, latitude, longitude, timeout=timeout, session=session
    )


def _store_stock_proxy(store_id, latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None):
    return _store_stock_live(
        store_id, latitude, longitude, http_client(session), timeout,
        mode="proxy",
    )


def _search_stores_login(keyword, latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None, limit=None):
    return _search_stores_mode(
        "login", keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit,
    )


def _search_stores_proxy(keyword, latitude, longitude, *, timeout=DEFAULT_TIMEOUT, session=None, limit=None):
    return _search_stores_mode(
        "proxy", keyword, latitude, longitude,
        timeout=timeout, session=session, limit=limit,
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


def _as_number(value) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _distance_m(lat, lng, store_lat, store_lng) -> float | None:
    if store_lat is None or store_lng is None:
        return None
    try:
        lat1, lon1 = float(lat), float(lng)
        lat2, lon2 = float(store_lat), float(store_lng)
    except (TypeError, ValueError):
        return None
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(6371 * c * 1000, 1)
