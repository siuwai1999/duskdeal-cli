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


def test_compact_with_pictures_keeps_picture_url_but_strips_coordinates():
    result = slim_payload(_payload(), compact=True, pictures=True)
    assert "picture_url" in _all_keys(result)
    assert "latitude" not in _all_keys(result)
    assert "longitude" not in _all_keys(result)
    assert result["stores"][0]["picture_url"] == "https://example.com/store.jpg"


def test_compact_with_coordinates_keeps_coordinates_but_strips_pictures():
    result = slim_payload(_payload(), compact=True, coordinates=True)
    keys = _all_keys(result)
    assert "latitude" in keys
    assert "longitude" in keys
    assert "picture_url" not in keys
    assert result["stores"][0]["latitude"] == 25.0


def test_compact_with_coordinates_and_pictures_returns_payload_unchanged():
    payload = _payload()
    result = slim_payload(payload, compact=True, coordinates=True, pictures=True)
    assert result == payload


def test_input_not_mutated_when_transforming():
    payload = _payload()
    snapshot = copy.deepcopy(payload)
    slim_payload(payload, compact=True)
    slim_payload(payload, no_pictures=True)
    assert payload == snapshot


def test_address_normalized_nfkc_in_full_mode():
    payload = {
        "address": "高雄市鹽埕區建國四路２６６號",
        "name": "Fake ２６６ Store",
    }
    result = slim_payload(payload)
    assert result["address"] == "高雄市鹽埕區建國四路266號"
    # Names are untouched, even with full-width digits.
    assert result["name"] == "Fake ２６６ Store"


def test_address_normalized_under_compact():
    payload = {
        "stores": [{
            "address": "高雄市鹽埕區建國四路２６６號  ",
            "latitude": 22.6307048797607,
            "picture_url": "https://example.com/store.jpg",
        }]
    }
    result = slim_payload(payload, compact=True)
    store = result["stores"][0]
    assert store["address"] == "高雄市鹽埕區建國四路266號"
    assert "latitude" not in store
    assert "picture_url" not in store


def test_coordinates_rounded_to_5dp_including_query():
    payload = {
        "latitude": 22.6307048797607,
        "longitude": 120.283317565918,
        "query": {"lat": 22.6307048797607, "lng": 120.283317565918},
    }
    result = slim_payload(payload)
    assert result["latitude"] == 22.6307
    assert result["longitude"] == 120.28332
    assert result["query"] == {"lat": 22.6307, "lng": 120.28332}
    # Booleans are not coordinates.
    assert slim_payload({"latitude": True})["latitude"] is True


def test_none_and_nonstring_address_unchanged():
    payload = {"address": None, "stores": [{"address": 123, "name": None}]}
    assert slim_payload(payload) == payload


def test_normalization_does_not_mutate_input():
    payload = {
        "address": "高雄市鹽埕區建國四路２６６號",
        "latitude": 22.6307048797607,
        "query": {"address": "高雄市鹽埕區建國四路２６６號", "lat": 22.6307048797607},
    }
    snapshot = copy.deepcopy(payload)
    slim_payload(payload)
    slim_payload(payload, compact=True, coordinates=True, pictures=True)
    assert payload == snapshot


@pytest.mark.parametrize(
    "argv",
    [
        ["nearby", "--lat", "25.0", "--lng", "121.5"],
        ["search", "鹽埕"],
        ["store", "fake-tw", "F001"],
    ],
)
def test_parser_slim_defaults_compact_on(fake_adapter, argv):
    args = build_parser().parse_args(argv)
    assert args.compact is True
    assert args.no_pictures is False
    assert args.pictures is False
    assert args.coordinates is False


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
    assert args.pictures is False
    assert args.coordinates is False


@pytest.mark.parametrize(
    "argv,extra",
    [
        (["nearby", "--lat", "25.0", "--lng", "121.5"], ["--coordinates"]),
        (["search", "鹽埕"], ["--coordinates"]),
        (["store", "fake-tw", "F001"], ["--coordinates"]),
        (["nearby", "--lat", "25.0", "--lng", "121.5"], ["--pictures"]),
        (["search", "鹽埕"], ["--pictures"]),
        (["store", "fake-tw", "F001"], ["--pictures"]),
    ],
)
def test_parser_slim_coordinates_and_pictures_flags(fake_adapter, argv, extra):
    args = build_parser().parse_args(argv + extra)
    if extra == ["--coordinates"]:
        assert args.coordinates is True
    else:
        assert args.pictures is True


@pytest.mark.parametrize(
    "argv",
    [
        ["nearby", "--lat", "25.0", "--lng", "121.5"],
        ["search", "鹽埕"],
        ["store", "fake-tw", "F001"],
    ],
)
def test_parser_no_compact_flag_removed(fake_adapter, argv):
    with pytest.raises(SystemExit):
        build_parser().parse_args(argv + ["--no-compact"])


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


def test_nearby_default_compact_strips_pictures_and_coordinates(fake_adapter, capsys):
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28",
        "--chain", "fake-tw",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    keys = _all_keys(data)
    assert "picture_url" not in keys
    assert "latitude" not in keys
    assert "longitude" not in keys
    assert data["stores"][0]["name"] == "Fake Store"


def test_nearby_pictures_keeps_pictures_but_strips_coordinates(fake_adapter, capsys):
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28",
        "--chain", "fake-tw", "--pictures",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    keys = _all_keys(data)
    assert "picture_url" in keys
    assert "latitude" not in keys
    assert "longitude" not in keys


def test_nearby_coordinates_keeps_coordinates_but_strips_pictures(fake_adapter, capsys):
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28",
        "--chain", "fake-tw", "--coordinates",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    keys = _all_keys(data)
    assert "picture_url" not in keys
    assert "latitude" in keys
    assert "longitude" in keys


def test_nearby_coordinates_and_pictures_keeps_both(fake_adapter, capsys):
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28",
        "--chain", "fake-tw", "--coordinates", "--pictures",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    keys = _all_keys(data)
    assert "picture_url" in keys
    assert "latitude" in keys
    assert "longitude" in keys


def test_parser_limit_defaults(fake_adapter):
    nearby_args = build_parser().parse_args(
        ["nearby", "--lat", "25.0", "--lng", "121.5"]
    )
    assert nearby_args.limit == 5
    assert nearby_args.no_limit is False

    nearby_no_limit = build_parser().parse_args(
        ["nearby", "--lat", "25.0", "--lng", "121.5", "--no-limit"]
    )
    assert nearby_no_limit.no_limit is True

    search_args = build_parser().parse_args(["search", "鹽埕"])
    assert search_args.limit == 10
    assert search_args.no_limit is False

    search_no_limit = build_parser().parse_args(["search", "鹽埕", "--no-limit"])
    assert search_no_limit.no_limit is True


def test_nearby_passes_default_limit_and_no_limit_to_adapter(fake_adapter, capsys):
    calls = []

    def nearby_stock(lat, lng, **kw):
        calls.append(kw)
        return [{
            "chain": "fake-tw", "store_id": "F001", "name": "Fake Store",
            "distance_m": 10.0, "total_qty": 1, "categories": [],
        }]

    module = types.SimpleNamespace(
        CHAIN="fake-tw",
        DISPLAY_NAME="Fake",
        FakeChainError=FakeChainError,
        nearby_stock=nearby_stock,
        store_stock=lambda store_id, lat, lng, **kw: None,
        search_stores=lambda keyword, lat, lng, **kw: [],
    )
    registry.register_module(module)

    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28", "--chain", "fake-tw",
    ]) == 0
    capsys.readouterr()
    assert main([
        "nearby", "--lat", "22.62", "--lng", "120.28", "--chain", "fake-tw",
        "--no-limit",
    ]) == 0
    capsys.readouterr()

    assert [call.get("limit") for call in calls] == [5, None]
