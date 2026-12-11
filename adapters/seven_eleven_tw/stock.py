"""Live i珍食 stock queries for 7-ELEVEN Taiwan.

Upstream: OPENPOINT LoveFood API
(``Search/FrontendStoreItemStock/GetNearbyStoreList`` and
``GetStoreDetail``). Responses carry item names and remaining
quantities only; prices come from ``catalog.products``.

Note: 7-ELEVEN Taiwan API requires a proxy token obtained through Cloudflare
Workers with Turnstile browser verification. For CLI usage, we fall back to
static catalog data when the live API is unavailable.
"""

from __future__ import annotations

import json
from pathlib import Path

import requests

# Static catalog fallback paths
CATALOG_DIR = Path(__file__).parent / "catalog"
DEFAULT_TIMEOUT = 20

# Cloudflare Worker proxy (requires Turnstile verification - not available in CLI)
PROXY_BASE_URL = "https://proxy.friendlycat.app/LoveFood/api"

# Static catalog URLs (no auth required)
STATIC_STORES_URL = "https://alan-cheng.github.io/Friendly-Cat/assets/seven_eleven_stores.json"
STATIC_PRODUCTS_URL = "https://alan-cheng.github.io/Friendly-Cat/assets/seven_eleven_products.json"


class SevenElevenError(RuntimeError):
    """The 7-ELEVEN upstream API failed or returned unexpected data."""


def nearby_stock(
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> list[dict]:
    """Return nearby stores with their near-expiry stock.

    The upstream API only queries by location, so we need to:
    1. Get store list from static/ live API
    2. Match stores to coordinates
    3. Get stock for each nearby store
    """
    http = session or requests

    # Try to get stores from static catalog (always works)
    stores = _load_static_stores(http)
    
    if not stores:
        raise SevenElevenError("Could not load 7-ELEVEN store catalog")

    # Filter stores by proximity to given coordinates
    nearby = _filter_stores_by_location(stores, latitude, longitude)

    if not nearby:
        return []

    # Get stock for nearby stores
    result = []
    for store in nearby[:10]:  # Limit to 10 nearest stores
        stock = _get_store_stock(store["store_id"], latitude, longitude, http)
        if stock:
            result.append(stock)

    return result


def store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> dict | None:
    """Return near-expiry stock for one store by store number.

    The upstream API only queries by coordinates, matching store by ID.
    Falls back to static store data if live API unavailable.
    """
    http = session or requests

    # Get store info from static catalog
    stores = _load_static_stores(http)
    
    if not stores:
        raise SevenElevenError("Could not load 7-ELEVEN store catalog")

    # Find the store by ID
    store = next((s for s in stores if s["store_id"] == store_id), None)
    
    if not store:
        return None

    stock = _get_stock_from_static_catalog(store_id, http)
    
    if stock is None:
        # Try live API (requires proxy token)
        stock = _get_store_stock(store_id, latitude, longitude, http)
    
    if stock is None:
        return None

    # Merge store info with stock
    return {
        "chain": "seven-eleven-tw",
        "store_id": store_id,
        "name": store.get("name"),
        "address": store.get("address"),
        "phone": store.get("phone"),
        "latitude": store.get("latitude"),
        "longitude": store.get("longitude"),
        "distance_m": store.get("distance_m"),
        "updated_at": store.get("updated_at"),
        "discount_rate": 0.7,  # 7-ELEVEN Taiwan uses 7折
        "total_qty": sum(
            cat.get("qty", 0) 
            for cat in stock.get("categories", [])
        ),
        "categories": stock.get("categories", []),
    }


def _load_static_stores(http: requests.Session) -> list[dict]:
    """Load store data from static GitHub Pages catalog."""
    try:
        response = http.get(STATIC_STORES_URL, timeout=DEFAULT_TIMEOUT)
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
        # Handle 7-ELEVEN format (serial, lat, lng, addr)
        # Handle FamilyMart format (store_id, latitude, longitude, address)
        store_id = (
            store.get("store_id") or 
            store.get("storeNo") or 
            store.get("storeId") or
            store.get("serial")
        )
        name = store.get("name") or store.get("storeName")
        address = store.get("address") or store.get("addr")
        phone = store.get("phone")
        latitude = store.get("latitude") or store.get("lat")
        longitude = store.get("longitude") or store.get("lng")
        region = store.get("region")
        
        result.append({
            "chain": "seven-eleven-tw",
            "store_id": store_id,
            "name": name,
            "address": address,
            "phone": phone,
            "latitude": latitude,
            "longitude": longitude,
            "region": region,
        })
    return result


def _filter_stores_by_location(
    stores: list[dict],
    lat: float,
    lng: float,
    max_distance_km: float = 5.0,
) -> list[dict]:
    """Filter stores within max_distance_km from given location."""
    from math import radians, sin, cos, sqrt, atan2

    # Haversine formula
    def distance(lat1, lon1, lat2, lon2):
        R = 6371  # Earth's radius in km
        dlat = radians(lat2 - lat1)
        dlon = radians(lon2 - lon1)
        a = sin(dlat/2)**2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon/2)**2
        c = 2 * atan2(sqrt(a), sqrt(1-a))
        return R * c

    result = []
    for store in stores:
        store_lat = store.get("latitude")
        store_lng = store.get("longitude")
        if store_lat is not None and store_lng is not None:
            dist = distance(lat, lng, store_lat, store_lng)
            store["distance_m"] = round(dist * 1000, 1)
            if dist <= max_distance_km:
                # Add default fields for static stores
                store.setdefault("discount_rate", 0.7)
                store.setdefault("total_qty", 0)
                store.setdefault("categories", [])
                store.setdefault("updated_at", None)
                result.append(store)
    
    result.sort(key=lambda s: s.get("distance_m", float("inf")))
    return result


def _get_store_stock(
    store_id: str,
    latitude: float,
    longitude: float,
    http: requests.Session,
) -> dict | None:
    """Get stock for a specific store from live API (requires proxy token)."""
    try:
        # This endpoint requires a valid proxy token
        # Without Turnstile verification, this will typically fail with 401
        response = http.post(
            f"{PROXY_BASE_URL}/Search/FrontendStoreItemStock/GetStoreDetail",
            json={
                "storeNo": store_id,
                "CurrentLocation": {
                    "Latitude": latitude,
                    "Longitude": longitude,
                }
            },
            headers=_HEADERS,
            timeout=DEFAULT_TIMEOUT,
        )
        
        if response.status_code == 401:
            return None  # Proxy token required
            
        response.raise_for_status()
        return response.json()
    except requests.RequestException:
        return None


def _get_stock_from_static_catalog(
    store_id: str,
    http: requests.Session,
) -> dict | None:
    """Get stock data from static products catalog (limited info)."""
    try:
        response = http.get(STATIC_PRODUCTS_URL, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        
        # Static catalog may have store-specific data or all products
        # For simplicity, return empty categories structure
        if isinstance(data, list):
            # List of products - group into categories
            categories = _group_products_into_categories(data)
            return {"categories": categories}
        elif isinstance(data, dict):
            return data
        return None
    except (requests.RequestException, ValueError):
        return None


def _group_products_into_categories(products: list[dict]) -> list[dict]:
    """Group products into categories for static catalog."""
    # Simplified categorization - just one category for all
    if not products:
        return []
    
    category_qty = sum(p.get("count", 1) for p in products)
    
    return [{
        "code": "A",
        "name": "即期商品",
        "qty": category_qty,
        "subcategories": [{
            "code": "001",
            "name": "所有商品",
            "qty": len(products),
            "products": [
                {
                    "code": p.get("id", p.get("productId", "unknown")),
                    "name": p.get("name") or p.get("productName", ""),
                    "qty": p.get("count", 1),
                }
                for p in products[:20]  # Limit for readability
            ]
        }]
    }]


def get_access_token() -> str:
    """Return a valid LoveFood access token, refreshing it if needed.
    
    NOTE: This requires a valid Cloudflare Worker proxy with Turnstile
    browser verification, which is not available in a pure CLI context.
    
    For production use, deploy your own Cloudflare Worker proxy following
    the pattern from Friendly-Cat's workers/711-proxy implementation.
    """
    raise NotImplementedError(
        "7-ELEVEN auth requires Cloudflare Worker proxy with Turnstile verification. "
        "See workers/711-proxy implementation in Friendly-Cat for reference."
    )


# HTTP headers matching browser requests
_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Content-Type": "application/json",
}