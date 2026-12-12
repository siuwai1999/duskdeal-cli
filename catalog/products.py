"""Product catalog facade: forwards to each adapter's own catalog.

All per-chain catalog logic (sources, fetching, formatting) lives in
``adapters/<chain>/catalog.py``; this module only dispatches by chain
id via ``adapters.registry`` so its public API is unchanged and
adding a chain never requires editing it.
"""

from __future__ import annotations

from adapters import registry

DEFAULT_TIMEOUT = 10


def lookup(chain: str, name: str) -> dict | None:
    """Return catalog info (price, image, ...) for a product, if known.

    Args:
        chain: Store chain id (registered chains)
        name: Product name to search for

    Returns:
        Dictionary with product info (id, name, price, picture_url, etc.)
        or None if not found
    """
    if not name:
        return None
    try:
        adapter = registry.get(chain)
        return adapter.catalog_lookup_product(name)
    except Exception:
        return None


def get_product_by_id(chain: str, product_id: str) -> dict | None:
    """Look up product by ID in the catalog for a specific chain.

    Args:
        chain: Store chain
        product_id: Product identifier/code

    Returns:
        Dictionary with product info or None
    """
    if not product_id:
        return None
    try:
        adapter = registry.get(chain)
        return adapter.catalog_get_product_by_id(product_id)
    except Exception:
        return None
