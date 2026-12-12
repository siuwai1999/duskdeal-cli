"""Address -> coordinates tests (cli/geocode + --address handling).

The geocoder is exercised through a fake session (no network), and
the CLI integration uses a fake registered adapter so ``nearby
--address`` can be proven end-to-end without real upstreams.
"""

from __future__ import annotations

import json
import types

import pytest

from adapters import registry
from adapters.base import AdapterError
from cli.geocode import (
    AddressNotFoundError,
    GeocodeError,
    geocode_address,
    resolve_coordinates,
)
from cli.main import main


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload=None, exc=None):
        self.payload = payload
        self.exc = exc
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers))
        if self.exc is not None:
            raise self.exc
        return FakeResponse(self.payload)


def test_geocode_address_parses_first_result():
    session = FakeSession([{"lat": "22.6247842", "lon": "120.2847437"}])
    lat, lng = geocode_address("高雄市鹽埕區大勇路106號", session=session)
    assert (lat, lng) == (22.6247842, 120.2847437)
    url, params, headers = session.calls[0]
    assert url == "https://nominatim.openstreetmap.org/search"
    # House-number addresses query the house-first spelling first.
    assert params["q"] == "106號, 大勇路, 鹽埕區, 高雄市"
    assert params["format"] == "jsonv2"
    assert "duskdeal-cli" in headers["User-Agent"]


def test_geocode_address_falls_back_to_house_number_first():
    """Nominatim misses '...106號' but matches '106號, 大勇路, 鹽埕區, 高雄市'."""

    class VariantSession(FakeSession):
        def get(self, url, params=None, headers=None, timeout=None):
            self.calls.append((url, params, headers))
            if params["q"].startswith("106號"):
                return FakeResponse([{"lat": "22.6247842", "lon": "120.2847437"}])
            return FakeResponse([])

    session = VariantSession()
    lat, lng = geocode_address("高雄市鹽埕區大勇路106號", session=session)
    assert (lat, lng) == (22.6247842, 120.2847437)
    # House-number-first spelling is tried immediately for such addresses.
    assert session.calls[0][1]["q"] == "106號, 大勇路, 鹽埕區, 高雄市"
    assert len(session.calls) == 1


def test_geocode_address_not_found():
    with pytest.raises(AddressNotFoundError):
        geocode_address("不存在的地址XYZ", session=FakeSession([]))
    with pytest.raises(AddressNotFoundError):
        geocode_address("  ", session=FakeSession([]))


def test_geocode_address_upstream_failure_is_geocode_error():
    with pytest.raises(GeocodeError):
        geocode_address("高雄市", session=FakeSession(exc=ConnectionError("down")))
    with pytest.raises(GeocodeError):
        geocode_address("高雄市", session=FakeSession([{"lat": "999", "lon": "0"}]))


def test_resolve_coordinates_precedence():
    # Explicit lat/lng pass through when no address is given.
    assert resolve_coordinates(None, 25.033, 121.565) == (25.033, 121.565)
    # Incomplete coords and no address -> None (caller decides policy).
    assert resolve_coordinates(None, 25.033, None) is None
    assert resolve_coordinates(None, None, None) is None
    # Address wins over explicit coords.
    session = FakeSession([{"lat": "22.6247842", "lon": "120.2847437"}])
    assert resolve_coordinates(
        "高雄市鹽埕區大勇路106號", 25.033, 121.565, session=session
    ) == (22.6247842, 120.2847437)


class FakeChainError(AdapterError):
    pass


@pytest.fixture()
def fake_adapter():
    registry.reset_registry()
    module = types.SimpleNamespace(
        CHAIN="fake-tw", DISPLAY_NAME="Fake", FakeChainError=FakeChainError,
        nearby_stock=lambda lat, lng, **kw: [{
            "chain": "fake-tw", "store_id": "F001", "name": "Fake Store",
            "distance_m": 0.0, "total_qty": 0, "categories": [],
            "query_lat": lat, "query_lng": lng,
        }],
        store_stock=lambda store_id, lat, lng, **kw: {
            "chain": "fake-tw", "store_id": store_id, "name": "Fake Store",
        },
    )
    registry.register_module(module)
    yield
    registry.reset_registry()


def test_nearby_address_is_geocoded_and_reported(fake_adapter, monkeypatch, capsys):
    # resolve_coordinates (imported into cli.nearby) calls the real
    # geocode_address via cli.geocode; patch it there.
    monkeypatch.setattr(
        "cli.geocode.geocode_address",
        lambda address, **kw: (22.6247842, 120.2847437),
    )

    assert main([
        "nearby", "--chain", "fake-tw",
        "--address", "高雄市鹽埕區大勇路106號",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["query"] == {
        "lat": 22.6247842, "lng": 120.2847437, "chain": "fake-tw",
        "address": "高雄市鹽埕區大勇路106號",
    }
    assert data["stores"][0]["query_lat"] == 22.6247842


def test_nearby_invalid_coordinates_rejected_without_upstream(fake_adapter, monkeypatch, capsys):
    def boom(*a, **kw):
        raise AssertionError("upstream must not be called for invalid coords")

    monkeypatch.setattr(registry.get("fake-tw").stock, "nearby_stock", boom)
    assert main([
        "nearby", "--chain", "fake-tw", "--lat", "999", "--lng", "999",
    ]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["error"]["code"] == "invalid_coordinates"


def test_nearby_without_coords_or_address_is_error(fake_adapter, capsys):
    assert main(["nearby", "--chain", "fake-tw"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["error"]["code"] == "missing_coordinates"


def test_nearby_address_not_found(fake_adapter, monkeypatch, capsys):
    def not_found(address, **kw):
        raise AddressNotFoundError(f"no coordinates found for address: {address}")

    monkeypatch.setattr("cli.geocode.geocode_address", not_found)
    assert main([
        "nearby", "--chain", "fake-tw", "--address", "不存在的地址XYZ",
    ]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["error"]["code"] == "address_not_found"
