"""Live i珍食 stock queries for 7-ELEVEN Taiwan.

Upstream: OPENPOINT LoveFood API on ``lovefood.openpoint.com.tw``
(``Search/FrontendStoreItemStock/GetNearbyStoreList`` and
``GetStoreDetail``), called directly with an access token obtained
via the ``v1/auth/exchange`` (+ ``v1/auth/refresh``) flow in
:mod:`adapters.seven_eleven_tw.auth`, matching the official LoveFood
web frontend. This module never calls Friendly-Cat's Cloudflare
Worker proxy (``proxy.friendlycat.app``).

When live credentials are not configured (see ``auth.py``), queries
fall back to the static store catalog published on GitHub Pages.
That catalog carries store locations only -- it has no per-store
stock -- so fallback results report empty stock and callers should
surface a warning saying so.
"""

from __future__ import annotations

import math

import requests

from adapters.seven_eleven_tw import auth

# Direct upstream LoveFood API (no CF Worker in between).
UPSTREAM_BASE_URL = "https://lovefood.openpoint.com.tw/LoveFood/api"
NEARBY_STORE_LIST_PATH = "Search/FrontendStoreItemStock/GetNearbyStoreList"
STORE_DETAIL_PATH = "Search/FrontendStoreItemStock/GetStoreDetail"

DEFAULT_TIMEOUT = 20
DISCOUNT_RATE = 0.7  # 7-ELEVEN Taiwan near-expiry items are 7折

# Static catalog fallback (GitHub Pages, not the CF Worker).
STATIC_STORES_URL = "https://alan-cheng.github.io/Friendly-Cat/assets/seven_eleven_stores.json"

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


class SevenElevenError(RuntimeError):
    """The 7-ELEVEN upstream API failed or returned unexpected data."""


def has_live_credentials() -> bool:
    """True when a member token can be exchanged for a live call."""
    return auth.has_live_credentials()


def get_access_token() -> str:
    """Re-exported for backwards compatibility; see ``auth`` module."""
    return auth.get_access_token()


# ---------------------------------------------------------------------------
# Public queries
# ---------------------------------------------------------------------------


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> list[dict]:
    """Return nearby stores with their near-expiry stock, nearest first.

    Uses the live LoveFood API when credentials are configured and
    raises :class:`SevenElevenError` if that call fails; otherwise
    falls back to the static catalog (stores only, no stock).
    """
    http = session or requests

    if has_live_credentials():
        return _nearby_stock_live(latitude, longitude, http, timeout)

    stores = _load_static_stores(http, timeout=timeout)
    if not stores:
        raise SevenElevenError("Could not load 7-ELEVEN store catalog")
    return _filter_stores_by_location(stores, latitude, longitude)


def store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> dict | None:
    """Return near-expiry stock for one store by store number.

    Uses the live LoveFood API when credentials are configured and
    raises :class:`SevenElevenError` if that call fails; otherwise
    falls back to static catalog store info (no stock), or ``None``
    when the store is not in the catalog.
    """
    http = session or requests

    if has_live_credentials():
        return _store_stock_live(store_id, latitude, longitude, http, timeout)

    stores = _load_static_stores(http, timeout=timeout)
    if not stores:
        raise SevenElevenError("Could not load 7-ELEVEN store catalog")

    store = next((s for s in stores if s["store_id"] == store_id), None)
    if not store:
        return None

    return {
        **store,
        "chain": "seven-eleven-tw",
        "store_id": store_id,
        "distance_m": _distance_m(
            latitude, longitude, store.get("latitude"), store.get("longitude")
        ),
        "updated_at": None,
        "discount_rate": DISCOUNT_RATE,
        "total_qty": 0,
        "categories": [],
        "stock_source": "static_catalog",
    }


# ---------------------------------------------------------------------------
# Live upstream calls (direct, no CF Worker)
# ---------------------------------------------------------------------------


def _post_live(path: str, body: dict, http, timeout: float) -> dict:
    """POST to the LoveFood API with a Bearer token.

    On 401 the token is renewed once via ``v1/auth/refresh``; if that
    fails, a fresh exchange is performed and the call retried once
    more. This mirrors the official web frontend's interceptor.
    """
    try:
        token = auth.get_access_token(http, timeout=timeout)
    except auth.SevenElevenAuthError as exc:
        raise SevenElevenError(str(exc)) from exc

    def do_post(access_token: str):
        try:
            return http.post(
                f"{UPSTREAM_BASE_URL}/{path}",
                params={"token": access_token},
                json=body,
                headers={**_HEADERS, "Authorization": f"Bearer {access_token}"},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise SevenElevenError(
                f"7-ELEVEN stock query failed: {exc}"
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
                raise SevenElevenError(str(exc)) from exc
        response = do_post(token)

    if response.status_code == 401:
        raise SevenElevenError("7-ELEVEN stock query failed (401 after token refresh)")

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

    if not isinstance(payload, dict):
        raise SevenElevenError("7-ELEVEN stock response was not an object")
    if payload.get("isSuccess") is False:
        raise SevenElevenError(
            str(payload.get("message") or "7-ELEVEN stock query was rejected")
        )
    return payload


def _nearby_stock_live(latitude, longitude, http, timeout) -> list[dict]:
    location = {"Latitude": latitude, "Longitude": longitude}
    payload = _post_live(
        NEARBY_STORE_LIST_PATH,
        {"CurrentLocation": location, "SearchLocation": location},
        http,
        timeout,
    )
    element = payload.get("element") or {}
    items = element.get("StoreStockItemList") if isinstance(element, dict) else None
    if not isinstance(items, list):
        raise SevenElevenError(
            "7-ELEVEN nearby response did not contain StoreStockItemList"
        )

    static_by_id = _static_stores_by_id(http, timeout)
    stores = [
        _normalize_live_store(item, static_by_id, latitude, longitude)
        for item in items
        if isinstance(item, dict)
    ]
    stores.sort(
        key=lambda s: s["distance_m"] if s["distance_m"] is not None else float("inf")
    )
    return stores


def _store_stock_live(store_id, latitude, longitude, http, timeout) -> dict:
    payload = _post_live(
        STORE_DETAIL_PATH,
        {
            "StoreNo": store_id,
            "CurrentLocation": {"Latitude": latitude, "Longitude": longitude},
        },
        http,
        timeout,
    )
    element = payload.get("element") or {}
    item = element.get("StoreStockItem") if isinstance(element, dict) else None
    if not isinstance(item, dict):
        raise SevenElevenError(
            "7-ELEVEN store detail response did not contain StoreStockItem"
        )

    static_by_id = _static_stores_by_id(http, timeout)
    store = _normalize_live_store(item, static_by_id, latitude, longitude)
    # GetStoreDetail must be for the store that was asked about.
    if store["store_id"] != store_id:
        raise SevenElevenError(
            f"7-ELEVEN store detail returned store {store['store_id']}, expected {store_id}"
        )
    return store


def _normalize_live_store(item: dict, static_by_id: dict, latitude, longitude) -> dict:
    """Normalize a LoveFood StoreStockItem to the CLI store schema.

    The store-level ``RemainingQty`` is authoritative for ``total_qty``
    (category/item counts are not summed into it), matching how
    Friendly-Cat's frontend reads these responses.
    """
    store_id = str(item.get("StoreNo") or "")
    static = static_by_id.get(store_id, {})
    categories = _normalize_live_categories(item.get("CategoryStockItems"))

    distance_m = _as_number(item.get("Distance"))
    if distance_m is None:
        distance_m = _distance_m(
            latitude,
            longitude,
            static.get("latitude"),
            static.get("longitude"),
        )

    total_qty = _as_number(item.get("RemainingQty"))
    if total_qty is None:
        total_qty = sum(cat["qty"] for cat in categories)

    return {
        "chain": "seven-eleven-tw",
        "store_id": store_id,
        "name": item.get("StoreName") or static.get("name"),
        "address": static.get("address"),
        "phone": static.get("phone"),
        "latitude": static.get("latitude"),
        "longitude": static.get("longitude"),
        "distance_m": distance_m,
        "updated_at": None,
        "discount_rate": DISCOUNT_RATE,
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
            products.append(
                {
                    "code": str(raw_product.get("ItemCode") or raw_product.get("code") or ""),
                    "name": raw_product.get("ItemName") or "",
                    "qty": int(qty),
                }
            )
        # GetNearbyStoreList categories carry no ItemList (summary only:
        # NodeID/Name/RemainingQty); keep them with empty products rather
        # than dropping the category entirely. GetStoreDetail populates
        # ItemList with the actual products.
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


def _as_number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Static catalog fallback / enrichment (GitHub Pages, not the CF Worker)
# ---------------------------------------------------------------------------


def _static_stores_by_id(http, timeout: float) -> dict[str, dict]:
    """Best-effort store directory lookup for address/coordinates."""
    try:
        stores = _load_static_stores(http, timeout=timeout)
    except Exception:
        return {}
    return {s["store_id"]: s for s in stores if s.get("store_id")}


def _load_static_stores(http, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """Load store data from the static GitHub Pages catalog."""
    try:
        response = http.get(STATIC_STORES_URL, timeout=timeout)
        response.raise_for_status()
        data = response.json()

        if isinstance(data, list):
            return _normalize_static_stores(data)
        elif isinstance(data, dict) and "stores" in data:
            return _normalize_static_stores(data["stores"])
        return []
    except (requests.RequestException, ValueError):
        return []


def _normalize_static_stores(stores: list[dict]) -> list[dict]:
    """Normalize static store data to match our schema.

    Handles multiple source formats:
    - 7-ELEVEN: serial, name, addr, lat, lng
    - FamilyMart: store_id, name, address, latitude, longitude
    """
    result = []
    for store in stores:
        store_id = (
            store.get("store_id")
            or store.get("storeNo")
            or store.get("storeId")
            or store.get("serial")
        )
        result.append(
            {
                "chain": "seven-eleven-tw",
                "store_id": str(store_id) if store_id is not None else None,
                "name": store.get("name") or store.get("storeName"),
                "address": store.get("address") or store.get("addr"),
                "phone": store.get("phone"),
                "latitude": store.get("latitude") or store.get("lat"),
                "longitude": store.get("longitude") or store.get("lng"),
                "region": store.get("region"),
            }
        )
    return result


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


def _filter_stores_by_location(
    stores: list[dict],
    lat: float,
    lng: float,
    max_distance_km: float = 5.0,
) -> list[dict]:
    """Filter stores within max_distance_km from given location."""
    result = []
    for store in stores:
        dist_m = _distance_m(lat, lng, store.get("latitude"), store.get("longitude"))
        if dist_m is None:
            continue
        store["distance_m"] = dist_m
        if dist_m <= max_distance_km * 1000:
            store["discount_rate"] = DISCOUNT_RATE
            store["total_qty"] = 0
            store["categories"] = []
            store["updated_at"] = None
            store["stock_source"] = "static_catalog"
            result.append(store)

    result.sort(key=lambda s: s.get("distance_m", float("inf")))
    return result
