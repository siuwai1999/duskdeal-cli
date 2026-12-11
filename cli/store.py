"""``duskdeal store`` — near-expiry stock at one specific store."""

from __future__ import annotations

import argparse

from adapters.family_mart_tw import stock as family_mart_stock
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("store", help="near-expiry stock at one store")
    parser.add_argument("chain", choices=["seven-eleven-tw", "family-mart-tw"])
    parser.add_argument("store_id", help="store number / code")
    parser.add_argument("--lat", type=float, help="latitude near the store (family-mart-tw)")
    parser.add_argument("--lng", type=float, help="longitude near the store (family-mart-tw)")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    if args.chain == "seven-eleven-tw":
        raise NotImplementedError("7-ELEVEN store is not implemented yet")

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

    emit({"command": "store", "store": store, "warnings": []})
    return 0
