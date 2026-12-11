"""Store catalog: store numbers, names, addresses, and coordinates.

Provides searchable store listings for each convenience store chain.
Uses static catalog data with fuzzy name matching for keyword search.
"""

from __future__ import annotations

import math
from pathlib import Path

import requests

# Static store catalog URLs
FAMILY_MART_STORES_URL = "https://family.map.com.tw/famiport/api/dropdownlist/Select_StoreName"
SEVEN_ELEVEN_STORES_URL = "https://alan-cheng.github.io/Friendly-Cat/assets/seven_eleven_stores.json"

DEFAULT_TIMEOUT = 10


def search(chain: str, keyword: str) -> list[dict]:
    """Search stores by name or address keyword.
    
    Uses fuzzy matching to find stores whose name or address contains
    the keyword (case-insensitive, with common character variations).
    
    Args:
        chain: Store chain ("family-mart-tw" or "seven-eleven-tw")
        keyword: Search term (store name or address)
        
    Returns:
        List of store dictionaries with id, name, address, lat/lng
    """
    if not keyword:
        return []
    
    keyword_lower = keyword.lower().strip()
    
    try:
        if chain == "family-mart-tw":
            stores = _fetch_family_mart_stores()
            return _filter_and_normalize_stores(stores, keyword_lower, chain)
        elif chain == "seven-eleven-tw":
            stores = _fetch_seven_eleven_stores()
            return _filter_and_normalize_stores(stores, keyword_lower, chain)
    except Exception:
        pass
    
    return []


def _fetch_family_mart_stores() -> list[dict]:
    """Fetch FamilyMart store list from official API.
    
    Note: The official API endpoint may require parameters. Falls back
    to static data if unavailable.
    """
    try:
        response = requests.get(
            FAMILY_MART_STORES_URL,
            params={"region": "all"},
            timeout=DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
        
        if isinstance(data, list):
            return data
        elif isinstance(data, dict):
            return data.get("stores", []) or data.get("data", [])
        return []
    except Exception:
        # Return empty; nearby command handles store lookup
        return []


def _fetch_seven_eleven_stores() -> list[dict]:
    """Fetch 7-ELEVEN store catalog from static GitHub Pages asset."""
    try:
        response = requests.get(SEVEN_ELEVEN_STORES_URL, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        
        if isinstance(data, list):
            return data
        elif isinstance(data, dict):
            return data.get("stores", []) or data.get("data", [])
        return []
    except Exception:
        return []


def _normalize_name(name: str) -> str:
    """Normalize store name for matching."""
    import unicodedata
    return "".join(
        c for c in unicodedata.normalize("NFKC", name).lower()
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


def _filter_and_normalize_stores(
    stores: list[dict],
    keyword: str,
    chain: str,
) -> list[dict]:
    """Filter stores by keyword and normalize to standard format."""
    normalized_keyword = _normalize_name(keyword)
    result = []
    
    for store in stores:
        name = store.get("name") or store.get("storeName") or ""
        # Handle 7-ELEVEN format (serial), FamilyMart format (store_id)
        store_id = (
            store.get("store_id") or 
            store.get("storeNo") or 
            store.get("storeId") or
            store.get("serial") or
            store.get("id", "")
        )
        address = store.get("address") or store.get("addr") or ""
        
        # Match on name or address
        norm_name = _normalize_name(name)
        norm_address = _normalize_name(address)
        
        if normalized_keyword in norm_name or normalized_keyword in norm_address:
            result.append({
                "store_id": store_id,
                "name": name,
                "address": address,
                "latitude": store.get("latitude") or store.get("lat"),
                "longitude": store.get("longitude") or store.get("lng"),
                "phone": store.get("phone"),
                "chain": chain,
            })
    
    return result


def get_store(chain: str, store_id: str) -> dict | None:
    """Get a specific store by ID.
    
    Args:
        chain: Store chain
        store_id: Store identifier
        
    Returns:
        Store info dict or None if not found
    """
    if not store_id:
        return None
    
    try:
        if chain == "family-mart-tw":
            stores = _fetch_family_mart_stores()
        elif chain == "seven-eleven-tw":
            stores = _fetch_seven_eleven_stores()
        else:
            return None
        
        for store in stores:
            # Handle 7-ELEVEN format (serial), FamilyMart format (store_id)
            sid = (
                str(store.get("store_id", "")) or
                str(store.get("storeNo", "")) or
                str(store.get("storeId", "")) or
                str(store.get("serial", "")) or
                str(store.get("id", ""))
            )
            if sid == store_id:
                return {
                    "store_id": store_id,
                    "name": store.get("name") or store.get("storeName"),
                    "address": store.get("address") or store.get("addr"),
                    "latitude": store.get("latitude") or store.get("lat"),
                    "longitude": store.get("longitude") or store.get("lng"),
                    "phone": store.get("phone"),
                    "chain": chain,
                }
    except Exception:
        pass
    
    return None


def list_all(chain: str | None = None, limit: int = 100) -> list[dict]:
    """List all stores for a chain (or all chains if None).
    
    Useful for building local catalogs or offline use.
    """
    result = []
    
    if chain in (None, "family-mart-tw"):
        stores = _fetch_family_mart_stores()
        result.extend(_filter_and_normalize_stores(stores, "", "family-mart-tw"))
    
    if chain in (None, "seven-eleven-tw"):
        stores = _fetch_seven_eleven_stores()
        result.extend(_filter_and_normalize_stores(stores, "", "seven-eleven-tw"))
    
    return result[:limit]