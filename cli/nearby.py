"""``duskdeal nearby`` — near-expiry stock at stores near a location."""

from __future__ import annotations

import argparse

from adapters.family_mart_tw import stock as family_mart_stock
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("nearby", help="near-expiry stock near a location")
    parser.add_argument("--lat", type=float, required=True, help="latitude")
    parser.add_argument("--lng", type=float, required=True, help="longitude")
    parser.add_argument(
        "--chain",
        choices=["seven-eleven-tw", "family-mart-tw", "all"],
        default="all",
    )
    parser.add_argument("--limit", type=int, default=None, help="max stores to return")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    if args.chain == "seven-eleven-tw":
        raise NotImplementedError("7-ELEVEN nearby is not implemented yet")

    try:
        stores = family_mart_stock.nearby_stock(args.lat, args.lng)
    except family_mart_stock.FamilyMartError as exc:
        emit_error("upstream_error", str(exc))
        return 2

    if args.limit is not None:
        stores = stores[: args.limit]

    warnings = []
    if args.chain == "all":
        warnings.append("seven-eleven-tw is not implemented yet; results cover family-mart-tw only")

    emit(
        {
            "command": "nearby",
            "query": {"lat": args.lat, "lng": args.lng, "chain": args.chain},
            "stores": stores,
            "warnings": warnings,
        }
    )
    return 0
