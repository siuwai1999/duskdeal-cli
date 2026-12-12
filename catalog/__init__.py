"""Catalog facades (stores/products), dispatched by chain id.

The catalogs themselves live in each adapter (``adapters/<chain>/catalog.py``);
this package only forwards calls via ``adapters.registry``.
"""
