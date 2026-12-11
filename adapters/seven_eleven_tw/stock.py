"""Live i珍食 stock queries for 7-ELEVEN Taiwan.

Upstream: OPENPOINT LoveFood API
(``Search/FrontendStoreItemStock/GetNearbyStoreList`` and
``GetStoreDetail``). Responses carry item names and remaining
quantities only; prices come from ``catalog.products``.
"""

from __future__ import annotations


def nearby_stock(latitude: float, longitude: float) -> list[dict]:
    """Return nearby stores with their near-expiry stock."""
    raise NotImplementedError("7-ELEVEN stock queries are not implemented yet")


def store_stock(store_no: str, latitude: float, longitude: float) -> dict:
    """Return near-expiry stock for a single store by store number."""
    raise NotImplementedError("7-ELEVEN stock queries are not implemented yet")
