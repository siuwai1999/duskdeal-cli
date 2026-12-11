"""``duskdeal search`` — find stores or products by keyword."""

from __future__ import annotations

import argparse
import difflib

from adapters.family_mart_tw import stock as family_mart_stock
from adapters.seven_eleven_tw import stock as seven_eleven_stock
from catalog.stores import search as catalog_search
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("search", help="search stores by name or address")
    parser.add_argument("keyword", help="search keyword for store name or address")
    parser.add_argument(
        "--chain",
        choices=["seven-eleven-tw", "family-mart-tw", "all"],
        default="all",
        help="convenience store chain to search (default: all)",
    )
    parser.add_argument(
        "--lat",
        type=float,
        default=25.033,
        help="reference latitude for distance calculation (default: Taipei City Hall)",
    )
    parser.add_argument(
        "--lng",
        type=float,
        default=121.565,
        help="reference longitude for distance calculation (default: Taipei City Hall)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="maximum number of stores to return (default: 10)",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    """Search for stores by keyword and return nearby discounted items."""
    keyword_lower = args.keyword.lower().strip()

    all_stores = []
    warnings = []

    # Search by chain(s)
    chains_to_search = (
        ["seven-eleven-tw", "family-mart-tw"]
        if args.chain == "all"
        else [args.chain]
    )

    for chain in chains_to_search:
        if chain == "family-mart-tw":
            stores = _search_family_mart(keyword_lower, args)
            all_stores.extend(stores)
        elif chain == "seven-eleven-tw":
            stores = _search_seven_eleven(keyword_lower, args)
            all_stores.extend(stores)

    # Sort by distance
    all_stores.sort(key=lambda s: s.get("distance_m", float("inf")))

    # Apply limit
    if args.limit is not None:
        all_stores = all_stores[: args.limit]

    if not all_stores:
        # Return empty result instead of error
        emit({
            "command": "search",
            "query": {"keyword": args.keyword, "chain": args.chain},
            "stores": [],
            "warnings": warnings,
        })
        return 0

    emit({
        "command": "search",
        "query": {"keyword": args.keyword, "chain": args.chain, "lat": args.lat, "lng": args.lng},
        "stores": all_stores,
        "warnings": warnings,
    })
    return 0


def _search_family_mart(keyword: str, args: argparse.Namespace) -> list[dict]:
    """Search FamilyMart stores using nearby endpoint with keyword filter."""
    try:
        # Get nearby stores and filter by keyword
        stores = family_mart_stock.nearby_stock(args.lat, args.lng)
        
        result = []
        for store in stores:
            name = store.get("name", "") or ""
            address = store.get("address", "") or ""
            
            # Simple keyword matching
            if keyword in name.lower() or keyword in address.lower():
                result.append(store)
        
        return result
    except family_mart_stock.FamilyMartError:
        return []


def _search_seven_eleven(keyword: str, args: argparse.Namespace) -> list[dict]:
    """Search 7-ELEVEN stores using static catalog."""
    warnings = []
    
    try:
        # Try to get stores from static catalog
        import requests
        stores = seven_eleven_stock._load_static_stores(requests.Session())
        
        if not stores:
            warnings.append("7-ELEVEN store catalog unavailable")
            return []
        
        result = []
        for store in stores:
            name = (store.get("name") or "")
            address = (store.get("address") or "")
            
            # Simple keyword matching (case-insensitive)
            if keyword in name.lower() or keyword in address.lower():
                # Add distance info
                import math
                lat = store.get("latitude")
                lng = store.get("longitude")
                if lat is not None and lng is not None:
                    # Haversine distance
                    R = 6371  # Earth's radius in km
                    dlat = math.radians(lat - args.lat)
                    dlon = math.radians(lng - args.lng)
                    a = (math.sin(dlat/2)**2 + 
                         math.cos(math.radians(args.lat)) * 
                         math.cos(math.radians(lat)) * 
                         math.sin(dlon/2)**2)
                    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
                    store["distance_m"] = round(R * c * 1000, 1)
                else:
                    store["distance_m"] = None
                
                result.append(store)
        
        return result
    except Exception:
        warnings.append("7-ELEVEN search unavailable")
        return []


def search_stores_by_keyword(
    keyword: str,
    chain: str = "all",
    lat: float = 25.033,
    lng: float = 121.565,
    limit: int = 10,
) -> list[dict]:
    """Programmatic API for searching stores by keyword.
    
    Args:
        keyword: Search term (store name or address)
        chain: Store chain ("seven-eleven-tw", "family-mart-tw", or "all")
        lat: Reference latitude
        lng: Reference longitude
        limit: Maximum number of results
        
    Returns:
        List of store dictionaries with near-expiry stock info
    """
    import argparse
    
    class Args:
        keyword = keyword
        chain = chain
        lat = lat
        lng = lng
        limit = limit
    
    return run(Args())