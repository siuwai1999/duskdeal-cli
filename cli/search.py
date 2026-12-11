"""``duskdeal search`` — find stores or products by keyword."""

from __future__ import annotations

import argparse


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("search", help="search stores by name or address")
    parser.add_argument("keyword")
    parser.add_argument(
        "--chain",
        choices=["seven-eleven-tw", "family-mart-tw", "all"],
        default="all",
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    raise NotImplementedError("search is not implemented yet")
