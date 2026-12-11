"""Product catalog: names, prices, and images per chain.

Live stock APIs return names/quantities without prices, so discounted
prices are computed by matching stock items against this catalog.
"""

from __future__ import annotations


def lookup(chain: str, name: str) -> dict | None:
    """Return catalog info (price, image, ...) for a product, if known."""
    raise NotImplementedError("Product catalog is not implemented yet")
