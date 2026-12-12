"""Store catalog facade: forwards to each adapter's own catalog.

All per-chain catalog logic (sources, fetching, normalization) lives
in ``adapters/<chain>/catalog.py``; this module only dispatches by
chain id via ``adapters.registry`` so its public API is unchanged and
adding a chain never requires editing it.
"""

from __future__ import annotations

from adapters import registry

DEFAULT_TIMEOUT = 10


def search(chain: str, keyword: str) -> list[dict]:
    """Search stores by name or address keyword for a chain.

    Args:
        chain: Store chain id (registered chains)
        keyword: Search term (store name or address)

    Returns:
        List of store dictionaries with id, name, address, lat/lng
    """
    if not keyword:
        return []
    try:
        adapter = registry.get(chain)
        return adapter.catalog_search_stores(keyword)
    except Exception:
        return []


def get_store(chain: str, store_id: str) -> dict | None:
    """Get a specific store by ID.

    Args:
        chain: Store chain id (registered chains)
        store_id: Store identifier

    Returns:
        Store info dict or None if not found
    """
    if not store_id:
        return None
    try:
        adapter = registry.get(chain)
        return adapter.catalog_get_store(store_id)
    except Exception:
        return None


def list_all(chain: str | None = None, limit: int = 100) -> list[dict]:
    """List all stores for a chain (or all registered chains if None).

    Useful for building local catalogs or offline use.
    """
    chains = [chain] if chain is not None else registry.chain_ids()
    result: list[dict] = []
    for chain_id in chains:
        try:
            result.extend(registry.get(chain_id).catalog_list_stores())
        except Exception:
            continue
    return result[:limit]
