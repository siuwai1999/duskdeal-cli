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

    Calls the OPENPOINT LoveFood API directly (no Cloudflare Worker)
    when mall credentials are configured; otherwise -- or when the
    live call fails -- falls back to the static store catalog, which
    has locations but no stock.
    """
    if not seven_eleven_stock.has_live_credentials():
        try:
            stores = seven_eleven_stock.nearby_stock(args.lat, args.lng)
        except seven_eleven_stock.SevenElevenError as exc:
            emit_error("upstream_error", str(exc))
            return [], [f"7-ELEVEN error: {exc}"]
        return stores, [
            "7-ELEVEN: live API credentials not configured "
            "(DUSKDEAL_711_MALL_KEY/MID/GID); using static store catalog, no live stock"
        ]

    try:
        return seven_eleven_stock.nearby_stock(args.lat, args.lng), []
    except seven_eleven_stock.SevenElevenError as exc:
        warnings = [
            f"7-ELEVEN live API failed ({exc}); using static store catalog, no live stock"
        ]
    except Exception as exc:  # pragma: no cover - defensive
        warnings = [
            f"7-ELEVEN live API failed ({exc}); using static store catalog, no live stock"
        ]

    try:
        import requests

        static_stores = seven_eleven_stock._load_static_stores(requests.Session())
        nearby = seven_eleven_stock._filter_stores_by_location(
            static_stores, args.lat, args.lng
        )
        return nearby, warnings
    except Exception as fallback_exc:  # pragma: no cover - defensive
        emit_error("upstream_error", str(fallback_exc))
        return [], warnings