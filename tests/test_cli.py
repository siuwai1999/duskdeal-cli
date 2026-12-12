"""Smoke tests for the CLI skeleton (offline: fake adapter, no network)."""

import json
import types

import pytest

from adapters import registry
from adapters.base import AdapterError
from cli.main import build_parser, main


class FakeChainError(AdapterError):
    pass


@pytest.fixture()
def fake_adapter():
    registry.reset_registry()
    module = types.SimpleNamespace(
        CHAIN="fake-tw",
        DISPLAY_NAME="Fake",
        FakeChainError=FakeChainError,
        nearby_stock=lambda lat, lng, **kw: [{
            "chain": "fake-tw", "store_id": "F001", "name": "Fake 鹽埕 Store",
            "address": "高雄市鹽埕區", "distance_m": 10.0,
            "total_qty": 1, "categories": [], "stock_source": "live",
        }],
        store_stock=lambda store_id, lat, lng, **kw: None,
        search_stores=lambda keyword, lat, lng, **kw: [{
            "chain": "fake-tw", "store_id": "F001", "name": "Fake 鹽埕 Store",
            "address": "高雄市鹽埕區", "distance_m": 10.0,
            "total_qty": 1, "categories": [], "stock_source": "live",
        }],
    )
    registry.register_module(module)
    yield
    registry.reset_registry()


def test_parser_has_subcommands():
    parser = build_parser()
    args = parser.parse_args(["nearby", "--lat", "22.62", "--lng", "120.28"])
    assert args.command == "nearby"
    assert args.chain == "all"


def test_search_command_works(fake_adapter, capsys):
    assert main(["search", "鹽埕", "--chain", "fake-tw"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["command"] == "search"
    assert isinstance(data["stores"], list)
    assert data["stores"][0]["name"] == "Fake 鹽埕 Store"


def test_version_flag(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.startswith("duskdeal")
