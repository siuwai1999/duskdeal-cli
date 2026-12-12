"""Store coordinate resolution: catalog coordinates beat defaults,
and a catalog miss falls back to the pre-existing behavior.

Regression tests for the field report where FamilyMart ``store``
without --lat/--lng exited 2 even for a resolvable ``pkeynew`` id,
while 7-ELEVEN silently used Taipei coordinates.
"""

from __future__ import annotations

import types

import pytest

from adapters.base import Adapter, MissingCoordinatesError

CATALOG_COORDS = (24.123, 120.456)
DEFAULT_COORDS = (25.033, 121.565)


def make_adapter(*, requires_coordinates=False, default_coordinates=None,
                 catalog_module=None):
    """Adapter over a fake stock module recording the coords it gets."""
    received: dict = {}

    stock = types.ModuleType("fake_stock")

    def store_stock(store_id, latitude, longitude, **kwargs):
        received["store_id"] = store_id
        received["latitude"] = latitude
        received["longitude"] = longitude
        return {"store_id": store_id}

    stock.store_stock = store_stock

    adapter = Adapter(
        chain="fake-tw",
        display_name="Fake",
        stock=stock,
        requires_coordinates=requires_coordinates,
        default_coordinates=default_coordinates,
        catalog_module=catalog_module,
    )
    return adapter, received


def make_catalog_module(get_store):
    catalog = types.ModuleType("fake_catalog")
    catalog.get_store = get_store
    return catalog


def test_catalog_hit_supplies_coordinates_when_required():
    catalog = make_catalog_module(
        lambda store_id: {"latitude": CATALOG_COORDS[0], "longitude": CATALOG_COORDS[1]}
    )
    adapter, received = make_adapter(
        requires_coordinates=True, catalog_module=catalog
    )

    store, warnings = adapter.store_detail("PKEY001", None, None)

    assert store == {"store_id": "PKEY001"}
    assert (received["latitude"], received["longitude"]) == CATALOG_COORDS
    assert warnings == ["Fake: using catalog coordinates for store lookup"]


def test_catalog_miss_still_raises_when_coordinates_required():
    catalog = make_catalog_module(lambda store_id: None)
    adapter, received = make_adapter(
        requires_coordinates=True, catalog_module=catalog
    )

    with pytest.raises(MissingCoordinatesError):
        adapter.store_detail("NOPE", None, None)
    assert received == {}


def test_catalog_coordinates_win_over_default():
    catalog = make_catalog_module(
        lambda store_id: {"latitude": CATALOG_COORDS[0], "longitude": CATALOG_COORDS[1]}
    )
    adapter, received = make_adapter(
        default_coordinates=DEFAULT_COORDS, catalog_module=catalog
    )

    store, warnings = adapter.store_detail("PKEY001", None, None)

    assert store == {"store_id": "PKEY001"}
    assert (received["latitude"], received["longitude"]) == CATALOG_COORDS
    assert warnings == ["Fake: using catalog coordinates for store lookup"]


def test_default_coordinates_used_on_catalog_miss():
    catalog = make_catalog_module(lambda store_id: None)
    adapter, received = make_adapter(
        default_coordinates=DEFAULT_COORDS, catalog_module=catalog
    )

    store, warnings = adapter.store_detail("PKEY001", None, None)

    assert store == {"store_id": "PKEY001"}
    assert (received["latitude"], received["longitude"]) == DEFAULT_COORDS
    assert warnings == ["Fake: using default coordinates for store lookup"]


def test_caller_coordinates_given_skip_catalog():
    def boom(store_id):
        raise AssertionError("catalog must not be consulted")

    catalog = make_catalog_module(boom)
    adapter, received = make_adapter(
        requires_coordinates=True, catalog_module=catalog
    )

    store, warnings = adapter.store_detail("PKEY001", 23.5, 119.25)

    assert store == {"store_id": "PKEY001"}
    assert (received["latitude"], received["longitude"]) == (23.5, 119.25)
    assert warnings == []
