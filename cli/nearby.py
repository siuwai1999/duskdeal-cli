"""``duskdeal nearby`` — near-expiry stock at stores near a location."""

from __future__ import annotations

import argparse

from adapters.family_mart_tw import stock as family_mart_stock
from adapters.seven_eleven_tw import stock as seven_eleven_stock
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("nearby", help="near-expiry stock near a location")
    parser.add_argument("--lat", type=float, required=True, help="latitude")
    parser.add_argument("--lng", type=float, required=True, help="longitude")
    parser.add_argument(
        "--chain",
        choices=["seven-eleven-tw", "family-mart-tw", "all"],
        default="all",
        help="convenience store chain (default: all)",
    )
    parser.add_argument("--limit", type=int, default=None, help="max stores to return")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    warnings = []
    stores = []

    # Fetch stores based on chain selection
    if args.chain == "seven-eleven-tw":
        stores, sev_warnings = _get_seven_eleven_stores(args)
        warnings.extend(sev_warnings)
    elif args.chain == "family-mart-tw":
        stores, fam_warnings = _get_family_mart_stores(args)
        warnings.extend(fam_warnings)
    else:  # all
        stores_sev, sev_warnings = _get_seven_eleven_stores(args)
        stores_fam, fam_warnings = _get_family_mart_stores(args)
        stores = stores_sev + stores_fam
        warnings.extend(sev_warnings)
        warnings.extend(fam_warnings)

    if args.limit is not None:
        stores = stores[: args.limit]

    emit({
        "command": "nearby",
        "query": {"lat": args.lat, "lng": args.lng, "chain": args.chain},
        "stores": stores,
        "warnings": warnings,
    })
    return 0


def _get_family_mart_stores(args) -> tuple[list[dict], list[str]]:
    """Get FamilyMart nearby stores with stock info."""
    try:
        stores = family_mart_stock.nearby_stock(args.lat, args.lng)
        return stores, []
    except family_mart_stock.FamilyMartError as exc:
        emit_error("upstream_error", str(exc))
        return [], [f"FamilyMart error: {exc}"]


def _get_seven_eleven_stores(args) -> tuple[list[dict], list[str]]:
    """Get 7-ELEVEN nearby stores with stock info.
    
    Uses static catalog when live API is unavailable (requires browser
    verification for Cloudflare Workers proxy token).
    """
    warnings = []
    
    try:
        # Try to get stores from static catalog
        stores = seven_eleven_stock.nearby_stock(args.lat, args.lng)
        
        if stores:
            return stores, warnings
        
        # If no results from live API, try static catalog
        warnings.append("7-ELEVEN live API unavailable; using static catalog")
        import requests
        
        static_stores = seven_eleven_stock._load_static_stores(requests.Session())
        nearby = seven_eleven_stock._filter_stores_by_location(
            static_stores, args.lat, args.lng
        )
        
        # Add empty stock for static stores
        for store in nearby:
            store["total_qty"] = 0
            store["categories"] = []
            store["discount_rate"] = 0.7
            store["updated_at"] = None
        
        return nearby, warnings
        
    except Exception as exc:
        # Last resort: try static catalog directly
        warnings.append(f"7-ELEVEN nearby failed: {exc}; using static catalog")
        
        import requests
        static_stores = seven_eleven_stock._load_static_stores(requests.Session())
        nearby = seven_eleven_stock._filter_stores_by_location(
            static_stores, args.lat, args.lng
        )
        
        for store in nearby:
            store["total_qty"] = 0
            store["categories"] = []
            store["discount_rate"] = 0.7
            store["updated_at"] = None
        
        return nearby, warnings