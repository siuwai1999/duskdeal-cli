"""``duskdeal store`` — near-expiry stock at one specific store."""

from __future__ import annotations

import argparse

from adapters.family_mart_tw import stock as family_mart_stock
from adapters.seven_eleven_tw import stock as seven_eleven_stock
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("store", help="near-expiry stock at one store")
    parser.add_argument("chain", choices=["seven-eleven-tw", "family-mart-tw"])
    parser.add_argument("store_id", help="store number / code")
    parser.add_argument(
        "--lat",
        type=float,
        help="latitude near the store (required for family-mart-tw)",
    )
    parser.add_argument(
        "--lng",
        type=float,
        help="longitude near the store (required for family-mart-tw)",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    warnings = []
    
    if args.chain == "seven-eleven-tw":
        return _handle_seven_eleven(args, warnings)
    elif args.chain == "family-mart-tw":
        return _handle_family_mart(args, warnings)
    
    return 0


def _handle_family_mart(args: argparse.Namespace, warnings: list[str]) -> int:
    """Handle FamilyMart store queries."""
    if args.lat is None or args.lng is None:
        emit_error(
            "missing_coordinates",
            "family-mart-tw store lookup needs --lat and --lng near the store",
        )
        return 2

    try:
        store = family_mart_stock.store_stock(args.store_id, args.lat, args.lng)
    except family_mart_stock.FamilyMartError as exc:
        emit_error("upstream_error", str(exc))
        return 2

    if store is None:
        emit_error("store_not_found", f"no family-mart-tw store {args.store_id} near the given coordinates")
        return 1

    emit({"command": "store", "store": store, "warnings": warnings})
    return 0


def _handle_seven_eleven(args: argparse.Namespace, warnings: list[str]) -> int:
    """Handle 7-ELEVEN store queries.
    
    Note: 7-ELEVEN live API requires browser verification for the
    Cloudflare Workers proxy token. Falls back to static catalog.
    """
    # 7-ELEVEN store queries should provide coordinates for accurate results
    if args.lat is None or args.lng is None:
        # Default to Taipei City Hall area as fallback
        args.lat = 25.033
        args.lng = 121.565
        warnings.append("7-ELEVEN: using default Taipei coordinates for store lookup")

    try:
        store = seven_eleven_stock.store_stock(args.store_id, args.lat, args.lng)
    except seven_eleven_stock.SevenElevenError as exc:
        emit_error("upstream_error", str(exc))
        return 2

    if store is None:
        # Try static catalog as fallback
        import requests
        static_store = seven_eleven_stock._load_static_stores(requests.Session())
        store = next(
            (s for s in static_store if s.get("store_id") == args.store_id),
            None
        )
        
        if store:
            warnings.append("7-ELEVEN: live API unavailable; using static catalog data")
            store = {
                "chain": "seven-eleven-tw",
                "store_id": args.store_id,
                "name": store.get("name"),
                "address": store.get("address"),
                "phone": store.get("phone"),
                "latitude": store.get("latitude"),
                "longitude": store.get("longitude"),
                "discount_rate": 0.7,
                "total_qty": 0,
                "categories": [],
            }

    if store is None:
        emit_error("store_not_found", f"no seven-eleven-tw store {args.store_id} found")
        return 1

    emit({"command": "store", "store": store, "warnings": warnings})
    return 0