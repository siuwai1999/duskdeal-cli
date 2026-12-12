"""Live i珍食 stock queries for 7-ELEVEN Taiwan.

Upstream: OPENPOINT LoveFood API on ``lovefood.openpoint.com.tw``
(``Search/FrontendStoreItemStock/GetNearbyStoreList`` and
``GetStoreDetail``), called directly with an access token obtained
via the ``v1/auth/exchange`` (+ ``v1/auth/refresh``) flow in
:mod:`adapters.seven_eleven_tw.auth`, matching the official LoveFood
web frontend. This module never calls Friendly-Cat's Cloudflare
Worker proxy (``proxy.friendlycat.app``), and there is no static
catalog fallback: without live credentials (see ``auth.py``) queries
raise :class:`SevenElevenError` instead of fabricating stock-free
store listings. Product prices are filled in from 7-ELEVEN's
official freshfoods feed directly (see
``adapters.seven_eleven_tw.catalog``).
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from adapters.base import AdapterError
from adapters.seven_eleven_tw import auth, catalog as seven_catalog

# Direct upstream LoveFood API (no CF Worker in between).
UPSTREAM_BASE_URL = "https://lovefood.openpoint.com.tw/LoveFood/api"
NEARBY_STORE_LIST_PATH = "Search/FrontendStoreItemStock/GetNearbyStoreList"
STORE_DETAIL_PATH = "Search/FrontendStoreItemStock/GetStoreDetail"
STORE_BY_ADDRESS_PATH = "Master/FrontendStore/GetStoreByAddress"
# Official 7-ELEVEN store locator (e-map); used only for phone
# numbers, which neither stock nor store-search payloads carry.
EMAP_URL = "https://emap.pcsc.com.tw/EMapSDK.aspx"
TAIPEI = ZoneInfo("Asia/Taipei")

DEFAULT_TIMEOUT = 20
# i珍食 discount is time-based, not a constant: 65折 10:00-17:00 and
# 20:00-03:00, 8折 19:00-19:59 (Asia/Taipei), no window otherwise.
# See catalog.current_discount_rate.

CHAIN = "seven-eleven-tw"
DISPLAY_NAME = "7-ELEVEN"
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

_EMAP_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://emap.pcsc.com.tw/emap.aspx",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
}


class SevenElevenError(AdapterError):
    """The 7-ELEVEN upstream API failed or returned unexpected data."""


def has_live_credentials() -> bool:
    """True when a member token can be exchanged for a live call."""
    return auth.has_live_credentials()


def get_access_token() -> str:
    """Re-exported for backwards compatibility; see ``auth`` module."""
    return auth.get_access_token()


def _require_live_credentials() -> None:
    if not has_live_credentials():
        raise SevenElevenError(
            "7-ELEVEN live API credentials not configured "
            "(DUSKDEAL_711_MALL_KEY/MID/GID or token broker); "
            "there is no static catalog fallback"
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
) -> list[dict]:
    """Return nearby stores with their near-expiry stock, nearest first.

    Live LoveFood API only; raises :class:`SevenElevenError` when no
    live credentials are configured or the call fails.
    """
    _require_live_credentials()
    http = session or requests
    return _nearby_stock_live(latitude, longitude, http, timeout)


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
    http = session or requests
    return _store_stock_live(store_id, latitude, longitude, http, timeout)


def stores_by_keyword(
    keyword: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> list[dict]:
    """Search stores by name/address keyword via the official LoveFood API.

    The keyword goes as a query parameter (matching the web
    frontend); the POST body is empty.  Returns catalog-normalized
    store dicts.  Raises :class:`SevenElevenError` on failure;
    callers that need fail-soft behavior should catch it.
    """
    _require_live_credentials()
    http = session or requests
    payload = _post_live(
        STORE_BY_ADDRESS_PATH,
        {},
        http,
        timeout,
        params={"keyword": keyword},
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
            "phone": None,
            "chain": CHAIN,
        }
        for item in element
        if isinstance(item, dict)
    ]


# ---------------------------------------------------------------------------
# Adapter hooks (see adapters.base.Adapter)
# ---------------------------------------------------------------------------


def search_stores(keyword: str, latitude: float, longitude: float) -> list[dict]:
    """Keyword search via the official store-by-address API (online).

    Unlike the default adapter search (which filters live nearby
    stock, whose payloads carry no addresses), this searches stores
    by name/address keyword nationwide and annotates each hit with
    its distance from the reference point.  Hits carry no stock
    quantities — use ``store_stock`` for those.
    """
    stores = stores_by_keyword(keyword)
    for store in stores:
        store["distance_m"] = _distance_m(
            latitude, longitude, store.get("latitude"), store.get("longitude")
        )
    return stores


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


# ---------------------------------------------------------------------------
# Live upstream calls (direct, no CF Worker)
# ---------------------------------------------------------------------------


def _post_live(path: str, body: dict, http, timeout: float, params: dict | None = None) -> dict:
    """POST to the LoveFood API with a Bearer token.

    On 401 the token is renewed once via ``v1/auth/refresh``; if that
    fails, a fresh exchange is performed and the call retried once
    more. This mirrors the official web frontend's interceptor.
    ``params`` are extra query parameters merged with ``token``.
    """
    try:
        token = auth.get_access_token(http, timeout=timeout)
    except auth.SevenElevenAuthError as exc:
        raise SevenElevenError(str(exc)) from exc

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


def _fill_store_info(stores: list[dict], latitude, longitude, http, timeout) -> None:
    """Fill address/coords/phone from official online sources, fail-soft.

    Stock payloads carry only StoreNo/StoreName/Distance/RemainingQty/
    IsOperateTime/CategoryStockItems.  Address + coordinates come from
    ``GetStoreByAddress`` queried by store number; phone numbers come
    from the official 7-ELEVEN e-map (``emap.pcsc.com.tw``) by
    city/town extracted from that address (cached per town).  Any
    failure leaves the ``None`` values untouched.
    """
    phone_cache: dict[tuple[str, str], dict[str, str]] = {}
    for store in stores:
        if (
            store.get("address") is None
            or store.get("latitude") is None
            or store.get("longitude") is None
        ):
            try:
                found = stores_by_keyword(
                    store["store_id"], timeout=timeout, session=http
                )
            except Exception:
                found = []
            match = next(
                (s for s in found if s.get("store_id") == store["store_id"]), None
            )
            if match is not None:
                for field in ("address", "latitude", "longitude", "phone"):
                    if store.get(field) is None and match.get(field) is not None:
                        store[field] = match[field]
        if store.get("distance_m") is None and store.get("latitude") is not None:
            store["distance_m"] = _distance_m(
                latitude, longitude, store.get("latitude"), store.get("longitude")
            )
        if not store.get("phone") and store.get("address"):
            phone = _phone_by_store_id(
                store["address"], store["store_id"], http, timeout, phone_cache
            )
            if phone:
                store["phone"] = phone


def _city_town_from_address(address: str) -> tuple[str, str] | None:
    """(city, town) from a leading ``XX市YY區``-style address, or None."""
    match = re.match(r"^\s*(.+?(?:市|縣))(.+?(?:區|鄉|鎮|市))", address or "")
    if not match:
        return None
    return match.group(1), match.group(2)


def _parse_emap_tel_by_id(text: str) -> dict[str, str]:
    """POIID -> Telno from an e-map SearchStore XML-ish response."""
    result: dict[str, str] = {}
    for block in (text or "").split("<GeoPosition>")[1:]:
        def tag(name: str) -> str:
            found = re.search(rf"<{name}>(.*?)</{name}>", block, re.S)
            return found.group(1).strip() if found else ""

        serial, tel = tag("POIID"), tag("Telno")
        if serial and tel:
            result[serial] = tel
    return result


def _emap_tel_by_id_for_town(city: str, town: str, http, timeout) -> dict[str, str]:
    try:
        response = http.post(
            EMAP_URL,
            data=f"commandid=SearchStore&city={city}&town={town}",
            headers=_EMAP_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        return _parse_emap_tel_by_id(response.text)
    except Exception:
        return {}


def _phone_by_store_id(address, store_id, http, timeout, cache) -> str | None:
    parsed = _city_town_from_address(address)
    if parsed is None:
        return None
    if parsed not in cache:
        cache[parsed] = _emap_tel_by_id_for_town(parsed[0], parsed[1], http, timeout)
    return cache[parsed].get(str(store_id))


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

    discount_rate = seven_catalog.current_discount_rate()
    stores = [
        _normalize_live_store(item, latitude, longitude, discount_rate)
        for item in items
        if isinstance(item, dict)
    ]
    _fill_store_info(stores, latitude, longitude, http, timeout)
    stores.sort(
        key=lambda s: s["distance_m"] if s["distance_m"] is not None else float("inf")
    )
    _enrich_store_prices(stores, http)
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

    store = _normalize_live_store(
        item, latitude, longitude, seven_catalog.current_discount_rate()
    )
    # GetStoreDetail must be for the store that was asked about.
    if store["store_id"] != store_id:
        raise SevenElevenError(
            f"7-ELEVEN store detail returned store {store['store_id']}, expected {store_id}"
        )
    _fill_store_info([store], latitude, longitude, http, timeout)
    _enrich_store_prices([store], http)
    return store


def _normalize_live_store(item: dict, latitude, longitude, discount_rate) -> dict:
    """Normalize a LoveFood StoreStockItem to the CLI store schema.

    The store-level ``RemainingQty`` is authoritative for ``total_qty``
    (category/item counts are not summed into it), matching how
    Friendly-Cat's frontend reads these responses.  The stock
    payloads carry no address/phone/coords/timestamp at all; those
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

    total_qty = _as_number(item.get("RemainingQty"))
    if total_qty is None:
        total_qty = sum(cat["qty"] for cat in categories)

    return {
        "chain": CHAIN,
        "store_id": store_id,
        "name": item.get("StoreName") or item.get("StoreShortName"),
        "address": item.get("Address") or item.get("address"),
        "phone": item.get("Phone") or item.get("Tel") or item.get("phone"),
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
            products.append(
                {
                    "code": str(raw_product.get("ItemCode") or raw_product.get("code") or ""),
                    "name": raw_product.get("ItemName") or "",
                    "qty": int(qty),
                    # Filled by catalog.enrich_products after normalization.
                    "price": None,
                    "discounted_price": None,
                    "picture_url": None,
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
