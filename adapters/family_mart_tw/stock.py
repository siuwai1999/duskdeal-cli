"""Live 友善食光 stock queries for FamilyMart Taiwan.

Upstream: ``POST https://stamp.family.com.tw/api/maps/MapProductInfo``
with a fixed ``ProjectCode`` and coordinates; no login or token needed.
Responses carry product codes, names, and quantities only; prices are
filled in from FamilyMart's official retail-search API directly
(``adapters.family_mart_tw.catalog``).
Stock is discounted to 70% (7折) and the
upstream data syncs roughly every 30 minutes.

Note: the stdlib ``urllib`` client gets its connection dropped by this
endpoint in some environments, so this adapter uses ``requests``.
"""

from __future__ import annotations

import requests

from adapters.base import AdapterError
from adapters.family_mart_tw import catalog as family_catalog

API_URL = "https://stamp.family.com.tw/api/maps/MapProductInfo"
PROJECT_CODE = "202106302"
CHAIN = "family-mart-tw"
DISPLAY_NAME = "FamilyMart"
# The upstream API only queries by coordinates, so store lookup
# requires --lat/--lng near the store (see adapters.base.Adapter).
REQUIRES_COORDINATES = True
DISCOUNT_RATE = 0.7  # 友善食光 (released from 17:00): any near-expiry item returned is 7折

# Online catalog/price sources live in adapters.family_mart_tw.catalog.

_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Origin": "https://www.family.com.tw",
    "Referer": "https://www.family.com.tw/",
}


class FamilyMartError(AdapterError):
    """The FamilyMart upstream API failed or returned unexpected data."""


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
) -> list[dict]:
    """Return nearby stores with their near-expiry stock, nearest first."""
    http = session or requests
    try:
        response = http.post(
            API_URL,
            json={
                "ProjectCode": PROJECT_CODE,
                "OldPKeys": [],
                "PostInfo": "",
                "Latitude": latitude,
                "Longitude": longitude,
            },
            headers=_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise FamilyMartError(f"FamilyMart stock query failed: {exc}") from exc

    if payload.get("code") != 1 or not isinstance(payload.get("data"), list):
        raise FamilyMartError(
            f"FamilyMart stock query returned unexpected payload: code={payload.get('code')!r}"
        )

    stores = [_normalize_store(store) for store in payload["data"]]
    stores.sort(key=lambda store: store["distance_m"] if store["distance_m"] is not None else float("inf"))

    # Prices are not in this payload; fill them from the official
    # retail-search API directly (see catalog.enrich_products).
    # Enrichment is best-effort and never fails the stock query.
    all_products = [
        product
        for store in stores
        for category in store["categories"]
        for subcategory in category["subcategories"]
        for product in subcategory["products"]
    ]
    try:
        family_catalog.enrich_products(all_products, session=http)
    except Exception:  # pragma: no cover - enrich_products already fails soft
        pass
    return stores


def store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
) -> dict | None:
    """Return near-expiry stock for one store, or None if not found nearby.

    The upstream API only queries by coordinates, so the store is
    matched by its ``oldPKey`` among the nearby results; pass
    coordinates at (or near) the store.
    """
    for store in nearby_stock(latitude, longitude, timeout=timeout, session=session):
        if store["store_id"] == store_id:
            return store
    return None


def _normalize_store(store: dict) -> dict:
    categories = []
    for category in store.get("info") or []:
        subcategories = []
        for subcategory in category.get("categories") or []:
            products = [
                {
                    "code": product.get("code"),
                    "name": product.get("name"),
                    "qty": product.get("qty", 0),
                    # Filled by catalog.enrich_products after normalization.
                    "price": None,
                    "discounted_price": None,
                    "picture_url": None,
                }
                for product in subcategory.get("products") or []
                if product.get("qty", 0) > 0
            ]
            if products:
                subcategories.append(
                    {
                        "code": subcategory.get("code"),
                        "name": subcategory.get("name"),
                        "qty": sum(product["qty"] for product in products),
                        "products": products,
                    }
                )
        if subcategories:
            categories.append(
                {
                    "code": category.get("code"),
                    "name": category.get("name"),
                    "qty": sum(sub["qty"] for sub in subcategories),
                    "subcategories": subcategories,
                }
            )

    return {
        "chain": CHAIN,
        "store_id": store.get("oldPKey"),
        "name": store.get("name"),
        "address": store.get("address"),
        "phone": store.get("tel"),
        "latitude": store.get("latitude"),
        "longitude": store.get("longitude"),
        "distance_m": store.get("distance"),
        "updated_at": store.get("updateDate"),
        "discount_rate": DISCOUNT_RATE,
        "total_qty": sum(category["qty"] for category in categories),
        "categories": categories,
    }
