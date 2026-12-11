"""Live 友善食光 stock queries for FamilyMart Taiwan.

Upstream: ``POST https://stamp.family.com.tw/api/maps/MapProductInfo``
with a fixed ``ProjectCode`` and coordinates; no login or token needed.
Responses carry product codes, names, and quantities only; prices come
from ``catalog.products``. Stock is discounted to 70% (7折) and the
upstream data syncs roughly every 30 minutes.

Note: the stdlib ``urllib`` client gets its connection dropped by this
endpoint in some environments, so this adapter uses ``requests``.
"""

from __future__ import annotations

import requests

API_URL = "https://stamp.family.com.tw/api/maps/MapProductInfo"
PROJECT_CODE = "202106302"
CHAIN = "family-mart-tw"
DISCOUNT_RATE = 0.7

_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Origin": "https://www.family.com.tw",
    "Referer": "https://www.family.com.tw/",
}


class FamilyMartError(RuntimeError):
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
