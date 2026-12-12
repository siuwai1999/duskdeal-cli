"""Tests for output slimming (--compact / --no-pictures)."""

import copy
import json
import types

import pytest

from adapters import registry
from adapters.base import AdapterError
from cli.main import build_parser, main
from output.slim import slim_payload


class FakeChainError(AdapterError):
    pass


def _payload():
    return {
        "command": "nearby",
        "picture_url": "https://example.com/top.jpg",
        "stores": [
            {
                "name": "Fake Store",
                "latitude": 25.0,
                "longitude": 121.5,
                "picture_url": "https://example.com/store.jpg",
                "categories": [
                    {
                        "name": "i珍食",
                        "products": [
                            {
                                "name": "便當",
                                "picture_url": "https://example.com/product.jpg",
                                "latitude": 25.1,
                                "longitude": 121.6,
                            }
                        ],
                    }
                ],
                "tags": ({"picture_url": "https://example.com/tag.jpg", "label": "x"},),
            }
        ],
    }


@pytest.fixture()
def fake_adapter():
    registry.reset_registry()
    module = types.SimpleNamespace(
        CHAIN="fake-tw",
        DISPLAY_NAME="Fake",
        FakeChainError=FakeChainError,
        nearby_stock=lambda lat, lng, **kw: [{
            "chain": "fake-tw", "store_id": "F001", "name": "Fake Store",
            "address": "高雄市鹽埕區", "distance_m": 10.0,
            "latitude": 22.62, "longitude": 120.28,
            "picture_url": "https://example.com/store.jpg",
            "total_qty": 1,
            "categories": [{
                "name": "i珍食",
                "products": [{
                    "name": "便當",
                    "picture_url": "https://example.com/product.jpg",
                    "latitude": 22.62, "longitude": 120.28,
                }],
            }],
            "stock_source": "live",
        }],
        store_stock=lambda store_id, lat, lng, **kw: None,
        search_stores=lambda keyword, lat, lng, **kw: [],
    )
    registry.register_module(module)
    yield
    registry.reset_registry()


def _all_keys(value):
    keys = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            keys |= _all_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            keys |= _all_keys(item)
    return keys


def test_neither_flag_returns_equal_payload():
    payload = _payload()
    result = slim_payload(payload)
    assert result == payload


def test_no_pictures_removes_nested_picture_url_but_keeps_coordinates():
    result = slim_payload(_payload(), no_pictures=True)
    assert "picture_url" not in _all_keys(result)
    assert result["stores"][0]["latitude"] == 25.0
    assert result["stores"][0]["longitude"] == 121.5
    assert result["stores"][0]["categories"][0]["products"][0]["latitude"] == 25.1


def test_compact_removes_picture_url_and_coordinates_nested():
    result = slim_payload(_payload(), compact=True)
    keys = _all_keys(result)
    assert "picture_url" not in keys
    assert "latitude" not in keys
    assert "longitude" not in keys
    assert result["stores"][0]["name"] == "Fake Store"


def test_input_not_mutated_when_transforming():
    payload = _payload()
    snapshot = copy.deepcopy(payload)
    slim_payload(payload, compact=True)
    slim_payload(payload, no_pictures=True)
    assert payload == snapshot


@pytest.mark.parametrize(
    "argv",
    [
        ["nearby", "--lat", "25.0", "--lng", "121.5"],
        ["search", "鹽埕"],
        ["store", "fake-tw", "F001"],
    ],
)
def test_parser_slim_defaults_false(fake_adapter, argv):
    args = build_parser().parse_args(argv)
    assert args.compact is False
    assert args.no_pictures is False


@pytest.mark.parametrize(
    "argv",
    [
        ["nearby", "--lat", "25.0", "--lng", "121.5", "--compact", "--no-pictures"],
        ["search", "鹽埕", "--compact", "--no-pictures"],
        ["store", "fake-tw", "F001", "--compact", "--no-pictures"],
    ],
)
def test_parser_slim_flags_true(fake_adapter, argv):
    args = build_parser().parse_args(argv)
    assert args.compact is True
    assert args.no_pictures is True


def test_nearby_compact_integration(fake_adapter, capsys):
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28",
        "--chain", "fake-tw", "--compact",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    keys = _all_keys(data)
    assert "picture_url" not in keys
    assert "latitude" not in keys
    assert "longitude" not in keys
    assert data["stores"][0]["name"] == "Fake Store"
