"""Product catalog: names, prices, and images per chain.

Live stock APIs return names/quantities without prices, so discounted
prices are computed by matching stock items against this catalog.

This module provides fallback product information from static catalogs
when live stock APIs don't include price data.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import requests

# Static catalog URLs from Friendly-Cat project
FAMILY_MART_PRODUCTS_URL = "https://raw.githubusercontent.com/Alan-Cheng/Friendly-Cat/main/family_products.json"
SEVEN_ELEVEN_PRODUCTS_URL = "https://alan-cheng.github.io/Friendly-Cat/assets/seven_eleven_products.json"

DEFAULT_TIMEOUT = 10


def lookup(chain: str, name: str) -> dict | None:
    """Return catalog info (price, image, ...) for a product, if known.
    
    Uses fuzzy matching to find products by name or partial name.
    
    Args:
        chain: Store chain ("family-mart-tw" or "seven-eleven-tw")
        name: Product name to search for
        
    Returns:
        Dictionary with product info (id, name, price, picture_url, etc.)
        or None if not found
    """
    if not name:
        return None
        
    try:
        if chain == "family-mart-tw":
            return _lookup_family_mart(name)
        elif chain == "seven-eleven-tw":
            return _lookup_seven_eleven(name)
    except Exception:
        pass
    
    return None


def _lookup_family_mart(name: str) -> dict | None:
    """Look up product in FamilyMart static catalog."""
    products = _fetch_family_mart_products()
    
    if not products:
        return None
    
    # Try exact match first
    name_normalized = _normalize_name(name)
    for product in products:
        if _normalize_name(product.get("title", "")) == name_normalized:
            return _format_catalog_entry(product)
    
    # Fall back to fuzzy match
    for product in products:
        if name_normalized in _normalize_name(product.get("title", "")):
            return _format_catalog_entry(product)
    
    return None


def _lookup_seven_eleven(name: str) -> dict | None:
    """Look up product in 7-ELEVEN static catalog."""
    products = _fetch_seven_eleven_products()
    
    if not products:
        return None
    
    name_normalized = _normalize_name(name)
    
    # Try to find matching product
    for product in products:
        if name_normalized in _normalize_name(product.get("name", "")):
            return _format_seven_eleven_entry(product)
    
    return None


def _normalize_name(name: str) -> str:
    """Normalize product name for comparison."""
    import unicodedata
    return "".join(
        c for c in unicodedata.normalize("NFKC", name).lower()
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


def _format_catalog_entry(product: dict) -> dict:
    """Format FamilyMart product for output."""
    return {
        "id": product.get("id"),
        "name": product.get("title"),
        "price": product.get("price"),
        "picture_url": product.get("picture_url"),
        "category": product.get("category"),
        "calories": product.get("Calories"),
        "protein": product.get("Protein"),
        "carb": product.get("Carb"),
        "fat": product.get("Fat"),
        "description": product.get("Description"),
    }


def _format_seven_eleven_entry(product: dict) -> dict:
    """Format 7-ELEVEN product for output."""
    return {
        "id": product.get("id"),
        "name": product.get("name"),
        "price": product.get("price"),
        "picture_url": product.get("picture_url"),
    }


def _fetch_family_mart_products() -> list[dict]:
    """Fetch FamilyMart product catalog from GitHub."""
    try:
        response = requests.get(FAMILY_MART_PRODUCTS_URL, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except Exception:
        return []


def _fetch_seven_eleven_products() -> list[dict]:
    """Fetch 7-ELEVEN product catalog from Friendly-Cat assets."""
    try:
        response = requests.get(SEVEN_ELEVEN_PRODUCTS_URL, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        
        if isinstance(data, list):
            return data
        elif isinstance(data, dict) and "products" in data:
            return data["products"]
        return []
    except Exception:
        return []


def get_product_by_id(chain: str, product_id: str) -> dict | None:
    """Look up product by ID in the catalog for a specific chain.
    
    Args:
        chain: Store chain
        product_id: Product identifier/code
        
    Returns:
        Dictionary with product info or None
    """
    if not product_id:
        return None
    
    products = _scan_products_by_id(chain, product_id)
    return _format_product(products[0]) if products else None


def _scan_products_by_id(chain: str, product_id: str) -> list[dict]:
    """Scan all products for a matching ID (partial match)."""
    products = _fetch_chain_products(chain)
    
    matches = []
    for p in products:
        pid = str(p.get("id", "")) or str(p.get("product_id", "")) or ""
        if product_id in pid or pid in product_id:
            matches.append(p)
    
    return matches


def _fetch_chain_products(chain: str) -> list[dict]:
    """Fetch products for a specific chain."""
    if chain == "family-mart-tw":
        return _fetch_family_mart_products()
    elif chain == "seven-eleven-tw":
        return _fetch_seven_eleven_products()
    return []


def _format_product(product: dict) -> dict:
    """Format a product entry for display."""
    if "picture_url" in product:  # FamilyMart format
        return _format_catalog_entry(product)
    else:  # 7-ELEVEN format
        return _format_seven_eleven_entry(product)