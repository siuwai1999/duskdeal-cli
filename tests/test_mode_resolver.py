"""Mode resolver tests: direct > login > proxy with auth-only fallback.

Fake stock modules declare ``MODE_HANDLERS`` (or legacy plain functions)
and record which handler ran, mirroring ``tests/test_adapter_registry.py``
fakes.  Legacy modules without ``MODE_HANDLERS`` must behave exactly as
before (single direct mode built from ``nearby_stock``/``store_stock``).
"""

from __future__ import annotations

import types

import pytest

from adapters.base import (
    Adapter,
    AdapterError,
    AuthExpiredError,
    AuthMissingError,
    Mode,
    adapter_from_module,
)


def _store(store_id):
    return {
        "chain": "fake-tw",
        "store_id": store_id,
        "name": f"Store {store_id}",
        "address": "Taipei",
        "latitude": 25.0,
        "longitude": 121.5,
        "distance_m": 10.0,
        "total_qty": 1,
        "categories": [],
    }


def _nearby_handler(module, label, store_id=None, error=None):
    def handler(latitude, longitude, limit=None, enrich=True):
        module.calls.append(label)
        if error is not None:
            raise error
        return [_store(store_id or label.upper())]

    return handler


def _store_handler(module, label, store_id=None, error=None):
    def handler(store_id_arg, latitude, longitude):
        module.calls.append(label)
        if error is not None:
            raise error
        return _store(store_id or label.upper())

    return handler


def _search_handler(module, label, store_id=None, error=None):
    def handler(keyword, latitude, longitude, limit=None):
        module.calls.append(label)
        if error is not None:
            raise error
        return [_store(store_id or label.upper())]

    return handler


def make_module(handlers=None, *, has_login=None, proxy=None):
    module = types.SimpleNamespace()
    module.CHAIN = "fake-tw"
    module.DISPLAY_NAME = "Fake"
    module.calls = []
    if handlers is not None:
        module.MODE_HANDLERS = handlers
    if has_login is not None:
        module.has_login_credentials = lambda: has_login
    if proxy is not None:
        module.proxy_available = lambda: proxy
    return module


def make_adapter(module):
    return adapter_from_module(module)


# -- contract surface ----------------------------------------------------


def test_mode_enum_and_order():
    assert Mode.DIRECT == "direct"
    assert Mode.LOGIN == "login"
    assert Mode.PROXY == "proxy"
    from adapters.base import MODE_ORDER

    assert MODE_ORDER == (Mode.DIRECT, Mode.LOGIN, Mode.PROXY)
    assert issubclass(AuthMissingError, AdapterError)
    assert issubclass(AuthExpiredError, AdapterError)


def test_modes_and_mode_available_hooks():
    module = make_module(
        {
            "login": {"nearby": _nearby_handler(make_module(), "x")},
            "proxy": {"nearby": _nearby_handler(make_module(), "y")},
        },
        has_login=False,
        proxy=True,
    )
    adapter = make_adapter(module)
    assert adapter.modes == (Mode.LOGIN, Mode.PROXY)
    assert adapter.mode_available(Mode.LOGIN) is False
    assert adapter.mode_available(Mode.PROXY) is True
    assert adapter.mode_available(Mode.DIRECT) is False


def test_mode_available_without_hooks_defaults_true():
    login_mod = make_module()
    proxy_mod = make_module()
    module = make_module(
        {
            "direct": {"nearby": _nearby_handler(login_mod, "d")},
            "login": {"nearby": _nearby_handler(login_mod, "l")},
            "proxy": {"nearby": _nearby_handler(proxy_mod, "p")},
        }
    )
    adapter = make_adapter(module)
    assert adapter.modes == (Mode.DIRECT, Mode.LOGIN, Mode.PROXY)
    assert adapter.mode_available(Mode.DIRECT) is True
    assert adapter.mode_available(Mode.LOGIN) is True
    assert adapter.mode_available(Mode.PROXY) is True


# -- nearby fallback rules (brief Step 1 a-e) ----------------------------


def test_direct_wins_when_declared():
    module = make_module()
    module.MODE_HANDLERS = {
        "direct": {"nearby": _nearby_handler(module, "direct", "D1")},
        "login": {"nearby": _nearby_handler(module, "login", "L1")},
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    result_stores, warnings = make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["direct"]
    assert result_stores[0]["store_id"] == "D1"
    assert warnings == []


def test_login_without_credentials_skips_to_proxy():
    module = make_module(has_login=False, proxy=True)
    module.MODE_HANDLERS = {
        "login": {"nearby": _nearby_handler(module, "login", "L1")},
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    stores, _warnings = make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["proxy"]
    assert stores[0]["store_id"] == "P1"


def test_login_auth_expired_falls_back_to_proxy():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "nearby": _nearby_handler(
                module, "login", error=AuthExpiredError("token expired")
            )
        },
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    result = make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["login", "proxy"]
    assert result[0][0]["store_id"] == "P1"


def test_login_auth_missing_falls_back_to_proxy():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "nearby": _nearby_handler(
                module, "login", error=AuthMissingError("no token")
            )
        },
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    stores, _warnings = make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["login", "proxy"]
    assert stores[0]["store_id"] == "P1"


def test_general_adapter_error_does_not_fall_back():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "nearby": _nearby_handler(
                module, "login", error=AdapterError("upstream down")
            )
        },
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    with pytest.raises(AdapterError, match="upstream down"):
        make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["login"]


def test_legacy_module_without_mode_handlers_calls_nearby_stock():
    module = make_module()

    def nearby_stock(latitude, longitude, limit=None, enrich=True):
        module.calls.append("legacy-nearby")
        return [_store("LEG1")]

    module.nearby_stock = nearby_stock
    module.store_stock = _store_handler(module, "legacy-store", "LEG1")
    adapter = make_adapter(module)
    assert adapter.modes == (Mode.DIRECT,)
    assert adapter.mode_available(Mode.DIRECT) is True
    stores, warnings = adapter.nearby(25.0, 121.5)
    assert module.calls == ["legacy-nearby"]
    assert stores[0]["store_id"] == "LEG1"
    assert warnings == []


def test_all_modes_auth_expired_raises_last_expired():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "nearby": _nearby_handler(
                module, "login", error=AuthExpiredError("login expired")
            )
        },
        "proxy": {
            "nearby": _nearby_handler(
                module, "proxy", error=AuthExpiredError("proxy expired")
            )
        },
    }
    with pytest.raises(AuthExpiredError, match="proxy expired"):
        make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["login", "proxy"]


def test_all_modes_auth_missing_raises_missing():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "nearby": _nearby_handler(
                module, "login", error=AuthMissingError("no login token")
            )
        },
        "proxy": {
            "nearby": _nearby_handler(
                module, "proxy", error=AuthMissingError("no proxy token")
            )
        },
    }
    with pytest.raises(AuthMissingError, match="no proxy token"):
        make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == ["login", "proxy"]


def test_no_available_mode_raises_auth_missing_without_calls():
    module = make_module(has_login=False, proxy=False)
    module.MODE_HANDLERS = {
        "login": {"nearby": _nearby_handler(module, "login", "L1")},
        "proxy": {"nearby": _nearby_handler(module, "proxy", "P1")},
    }
    with pytest.raises(AuthMissingError):
        make_adapter(module).nearby(25.0, 121.5)
    assert module.calls == []


# -- store_detail --------------------------------------------------------


def test_store_detail_auth_expired_falls_back():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "store": _store_handler(
                module, "login", error=AuthExpiredError("expired")
            )
        },
        "proxy": {"store": _store_handler(module, "proxy", "P1")},
    }
    store, warnings = make_adapter(module).store_detail("P1", 25.0, 121.5)
    assert module.calls == ["login", "proxy"]
    assert store["store_id"] == "P1"
    assert warnings == []


def test_store_detail_legacy_store_stock():
    module = make_module()
    module.nearby_stock = _nearby_handler(module, "legacy-nearby", "LEG1")
    module.store_stock = _store_handler(module, "legacy-store", "LEG1")
    adapter = make_adapter(module)
    store, warnings = adapter.store_detail("LEG1", 25.0, 121.5)
    assert module.calls == ["legacy-store"]
    assert store["store_id"] == "LEG1"
    assert warnings == []


def test_directly_constructed_adapter_resolves_legacy_modes():
    module = types.ModuleType("fake_stock")
    module.CHAIN = "fake-tw"
    received = {}

    def store_stock(store_id, latitude, longitude):
        received["coords"] = (latitude, longitude)
        return {"store_id": store_id}

    module.store_stock = store_stock
    adapter = Adapter(
        chain="fake-tw",
        display_name="Fake",
        stock=module,
        requires_coordinates=False,
        default_coordinates=(25.033, 121.565),
    )
    assert adapter.modes == (Mode.DIRECT,)
    store, warnings = adapter.store_detail("S1", None, None)
    assert store == {"store_id": "S1"}
    assert received["coords"] == (25.033, 121.565)
    assert warnings == ["Fake: using default coordinates for store lookup"]


# -- search_with_warnings -------------------------------------------------


def test_search_auth_expired_falls_back():
    module = make_module()
    module.MODE_HANDLERS = {
        "login": {
            "search": _search_handler(
                module, "login", error=AuthExpiredError("expired")
            )
        },
        "proxy": {"search": _search_handler(module, "proxy", "P1")},
    }
    stores, warnings = make_adapter(module).search_with_warnings(
        "Store", 25.0, 121.5
    )
    assert module.calls == ["login", "proxy"]
    assert stores[0]["store_id"] == "P1"
    assert warnings == []


def test_search_without_handler_uses_selected_mode_nearby_fallback():
    module = make_module()
    module.MODE_HANDLERS = {
        "proxy": {
            "nearby": _nearby_handler(module, "proxy-nearby", "P1"),
            "search": None,
        },
    }
    stores, warnings = make_adapter(module).search_with_warnings(
        "Store", 25.0, 121.5
    )
    assert module.calls == ["proxy-nearby"]
    assert stores[0]["store_id"] == "P1"
    assert warnings == []


def test_legacy_with_warnings_hooks_preserved():
    module = make_module()

    def nearby_with_warnings(latitude, longitude, **kwargs):
        module.calls.append("legacy-nearby-hook")
        return [_store("LEG1")], ["nearby warning"]

    def store_with_warnings(store_id, latitude, longitude):
        module.calls.append(("legacy-store-hook", latitude, longitude))
        return _store("LEG1"), ["store warning"]

    module.nearby_with_warnings = nearby_with_warnings
    module.store_with_warnings = store_with_warnings
    module.nearby_stock = _nearby_handler(module, "legacy-nearby", "LEG1")
    module.store_stock = _store_handler(module, "legacy-store", "LEG1")
    adapter = make_adapter(module)

    stores, warnings = adapter.nearby(25.0, 121.5)
    assert stores[0]["store_id"] == "LEG1"
    assert warnings == ["nearby warning"]

    # Hook-style handlers receive possibly-None coordinates (base does
    # not apply its own default/missing handling before them).
    store, warnings = adapter.store_detail("LEG1", None, None)
    assert store["store_id"] == "LEG1"
    assert warnings == ["store warning"]
    assert module.calls[-1] == ("legacy-store-hook", None, None)


def test_direct_missing_ops_supplemented_from_legacy():
    module = make_module()
    module.MODE_HANDLERS = {
        Mode.DIRECT: {"nearby": _nearby_handler(module, "direct", "D1")},
    }
    module.store_stock = _store_handler(module, "legacy-store", "D1")
    adapter = make_adapter(module)
    assert adapter.modes == (Mode.DIRECT,)
    store, _warnings = adapter.store_detail("D1", 25.0, 121.5)
    assert module.calls == ["legacy-store"]
    assert store["store_id"] == "D1"


def test_search_legacy_without_search_stores_uses_nearby_filter():
    module = make_module()
    module.nearby_stock = _nearby_handler(module, "legacy-nearby", "LEG1")
    module.store_stock = _store_handler(module, "legacy-store", "LEG1")
    # No search_stores attr: default path filters nearby by keyword.
    stores, warnings = make_adapter(module).search_with_warnings(
        "no-such-store", 25.0, 121.5
    )
    assert stores == []
    assert warnings == []
