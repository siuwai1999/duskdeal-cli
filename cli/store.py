"""``duskdeal store`` — near-expiry stock at one specific store.

Chain-agnostic: the chains offered and dispatched come from
``adapters.registry``, so adding a chain needs no change here.
Per-chain differences (coordinates required vs. defaulted)
live in the adapter descriptor/hooks; see
``adapters.base.Adapter.store_detail``.
"""

from __future__ import annotations

import argparse

from adapters import registry
from adapters.base import AdapterError, MissingCoordinatesError
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("store", help="near-expiry stock at one store")
    parser.add_argument("chain", choices=registry.chain_ids())
    parser.add_argument("store_id", help="store number / code")
    required_for = [
        a.chain for a in registry.all_adapters() if a.requires_coordinates
    ]
    coord_hint = (
        f" (required for {', '.join(required_for)})" if required_for else ""
    )
    parser.add_argument(
        "--lat",
        type=float,
        help=f"latitude near the store{coord_hint}",
    )
    parser.add_argument(
        "--lng",
        type=float,
        help=f"longitude near the store{coord_hint}",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    adapter = registry.get(args.chain)

    try:
        store, warnings = adapter.store_detail(args.store_id, args.lat, args.lng)
    except MissingCoordinatesError as exc:
        emit_error("missing_coordinates", str(exc))
        return 2
    except AdapterError as exc:
        emit_error("upstream_error", str(exc))
        return 2

    if store is None:
        if adapter.requires_coordinates:
            detail = (
                f"no {args.chain} store {args.store_id} "
                "near the given coordinates"
            )
        else:
            detail = f"no {args.chain} store {args.store_id} found"
        emit_error("store_not_found", detail)
        return 1

    emit({"command": "store", "store": store, "warnings": warnings})
    return 0
