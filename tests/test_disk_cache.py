"""On-disk cache tests (P0): directory, price index, geocode, broker token.

The CLI is a fresh process per invocation, so the in-process caches are
worthless across runs; these tests prove the disk layer survives a
simulated process restart (in-process caches reset) and honours
TTL / stale-fallback / --no-cache semantics.
"""

from __future__ import annotations

import json
import os
import stat
import time

import pytest

from adapters import cache
from adapters.family_mart_tw import catalog as family_catalog
from adapters.seven_eleven_tw import catalog as seven_catalog
from cli.geocode import geocode_address


@pytest.fixture(autouse=True)
def reset_inprocess_caches():
    family_catalog._stores_cache = None
    seven_catalog._price_index_cache = None
    yield
    family_catalog._stores_cache = None
    seven_catalog._price_index_cache = None


def _age_all_entries(seconds: float) -> None:
    for path in cache.cache_dir().glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["fetched_at"] = time.time() - seconds
        path.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# cache primitive
# ---------------------------------------------------------------------------


def test_cache_roundtrip_and_freshness():
    assert cache.write_entry("k1", "test-ns", {"v": 1})
    assert cache.read_fresh("k1", "test-ns", ttl=3600) == {"v": 1}
    _age_all_entries(7200)
    assert cache.read_fresh("k1", "test-ns", ttl=3600) is None
    # Stale entries stay readable for fallback.
    payload, fetched_at = cache.read_entry("k1", "test-ns")
    assert payload == {"v": 1}
    assert fetched_at < time.time() - 3600


def test_cache_disabled_by_env(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_NO_CACHE", "1")
    assert cache.enabled() is False
    assert cache.write_entry("k1", "test-ns", {"v": 1}) is False
    assert cache.read_entry("k1", "test-ns") is None


def test_cache_force_disabled_context_restores():
    assert cache.enabled() is True
    with cache.force_disabled():
        assert cache.enabled() is False
        assert cache.write_entry("k1", "test-ns", {"v": 1}) is False
    assert cache.enabled() is True


def test_cache_corrupt_entry_is_a_miss():
    assert cache.write_entry("k1", "test-ns", {"v": 1})
    for path in cache.cache_dir().glob("*.json"):
        path.write_text("not json{{", encoding="utf-8")
    assert cache.read_entry("k1", "test-ns") is None
    assert cache.read_fresh("k1", "test-ns", ttl=3600) is None


def test_cache_private_entry_has_600_mode():
    assert cache.write_entry("secret", "test-ns", {"token": "x"}, private=True)
    path = next(cache.cache_dir().glob("*.json"))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_cache_status_lists_entries():
    cache.write_entry("a", "ns-one", 1)
    cache.write_entry("b", "ns-two", 2)
    status = cache.cache_status()
    assert status["enabled"] is True
    assert status["dir"] == str(cache.cache_dir())
    namespaces = {e["name"] for e in status["entries"]}
    assert namespaces == {"ns-one", "ns-two"}


# ---------------------------------------------------------------------------
# FamilyMart store directory (24h TTL + stale fallback)
# ---------------------------------------------------------------------------

RAW_STORES = [{
    "pkeynew": "022915", "Name": "全家高雄大仁店",
    "addr": "高雄市鹽埕區大仁路59號",
    "py_wgs84": 22.625015, "px_wgs84": 120.285308,
}]


class FakeStoresSession:
    def __init__(self, fail=False):
        self.fail = fail
        self.posts = 0

    def post(self, url, **kwargs):
        self.posts += 1
        if self.fail:
            raise ConnectionError("down")

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return RAW_STORES

        return Resp()


def test_family_directory_disk_cache_survives_inprocess_reset():
    session = FakeStoresSession()
    stores = family_catalog.list_stores(session=session)
    assert stores[0]["name"] == "全家高雄大仁店"
    assert session.posts == 1

    # Simulate a new CLI process: in-process cache gone, network down.
    family_catalog._stores_cache = None
    failing = FakeStoresSession(fail=True)
    stores2 = family_catalog.list_stores(session=failing)
    assert stores2 == stores
    assert failing.posts == 0  # disk hit, no network


def test_family_directory_stale_disk_fallback_on_refresh_failure(monkeypatch):
    stores = family_catalog.list_stores(session=FakeStoresSession())
    _age_all_entries(25 * 3600)  # past the 24h TTL
    family_catalog._stores_cache = None
    monkeypatch.setattr(
        family_catalog, "_spawn_background_refresh", lambda: False
    )
    failing = FakeStoresSession(fail=True)
    assert family_catalog.list_stores(session=failing) == stores


def test_family_directory_serves_stale_and_spawns_background_refresh(monkeypatch):
    stores = family_catalog.list_stores(session=FakeStoresSession())
    _age_all_entries(25 * 3600)
    family_catalog._stores_cache = None
    spawned = []
    monkeypatch.setattr(
        family_catalog, "_spawn_background_refresh",
        lambda: spawned.append(True) or True,
    )
    failing = FakeStoresSession(fail=True)
    # Stale served immediately: no network attempt on this path.
    assert family_catalog.list_stores(session=failing) == stores
    assert failing.posts == 0
    assert spawned == [True]


def test_family_directory_beyond_grace_refreshes_synchronously(monkeypatch):
    stores = family_catalog.list_stores(session=FakeStoresSession())
    _age_all_entries(8 * 24 * 3600)  # beyond the serve-stale grace
    family_catalog._stores_cache = None
    spawned = []
    monkeypatch.setattr(
        family_catalog, "_spawn_background_refresh",
        lambda: spawned.append(True) or True,
    )
    failing = FakeStoresSession(fail=True)
    assert family_catalog.list_stores(session=failing) == stores
    assert failing.posts == 1  # synchronous refresh attempted
    assert spawned == []  # no background spawn beyond grace


def test_family_directory_spawn_failure_falls_back_to_sync(monkeypatch):
    family_catalog.list_stores(session=FakeStoresSession())
    _age_all_entries(25 * 3600)
    family_catalog._stores_cache = None
    monkeypatch.setattr(
        family_catalog, "_spawn_background_refresh", lambda: False
    )
    session = FakeStoresSession()
    stores = family_catalog.list_stores(session=session)
    assert stores[0]["name"] == "全家高雄大仁店"
    assert session.posts == 1  # sync refresh happened


def test_family_directory_no_cache_never_touches_disk(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_NO_CACHE", "1")
    assert family_catalog.list_stores(session=FakeStoresSession(fail=True)) == []


# ---------------------------------------------------------------------------
# 7-ELEVEN freshfoods price index (24h TTL, only complete fetches persist)
# ---------------------------------------------------------------------------

PRICE_XML = (
    "<root><Item><name>鮭魚飯糰</name><price>79</price>"
    "<image>salmon.png</image></Item></root>"
).encode("utf-8")


class FakePriceSession:
    def __init__(self, succeed_categories=99, fail=False):
        self.succeed = succeed_categories
        self.fail = fail
        self.gets = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets += 1
        if self.fail or int(params[""]) >= self.succeed:
            raise ConnectionError("down")

        class Resp:
            content = PRICE_XML

            def raise_for_status(self):
                pass

        return Resp()


def test_seven_price_index_disk_cache():
    session = FakePriceSession()
    index = seven_catalog._load_price_index(session)
    entry = index[seven_catalog.normalize_name("鮭魚飯糰")]
    assert entry["price"] == 79

    seven_catalog._price_index_cache = None  # new process
    failing = FakePriceSession(fail=True)
    index2 = seven_catalog._load_price_index(failing)
    assert index2[seven_catalog.normalize_name("鮭魚飯糰")]["price"] == 79
    assert failing.gets == 0


def test_seven_price_index_partial_fetch_not_disk_cached():
    session = FakePriceSession(succeed_categories=1)
    index = seven_catalog._load_price_index(session)
    assert index  # partial in-process result still usable
    seven_catalog._price_index_cache = None
    failing = FakePriceSession(fail=True)
    assert seven_catalog._load_price_index(failing) == {}


def test_seven_price_fetch_timeout_is_enrichment_deadline():
    seen_timeouts = []

    class RecordingSession(FakePriceSession):
        def get(self, url, params=None, headers=None, timeout=None):
            seen_timeouts.append(timeout)
            return super().get(url, params=params, headers=headers, timeout=timeout)

    seven_catalog._load_price_index(RecordingSession())
    assert seen_timeouts and all(t is not None and t <= 5 for t in seen_timeouts)


# ---------------------------------------------------------------------------
# Geocode (long-lived disk cache; no Nominatim repeat queries)
# ---------------------------------------------------------------------------


class FakeGeocodeSession:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        if self.fail:
            raise ConnectionError("down")

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return [{"lat": "22.6247842", "lon": "120.2847437"}]

        return Resp()


def test_geocode_result_disk_cached():
    first = FakeGeocodeSession()
    coords = geocode_address("高雄市鹽埕區大勇路106號", session=first)
    assert first.calls == 1

    failing = FakeGeocodeSession(fail=True)
    assert geocode_address("高雄市鹽埕區大勇路106號", session=failing) == coords
    assert failing.calls == 0


# ---------------------------------------------------------------------------
# Exchange access token (disk-cached until expiry, chmod 600; the
# token broker is retired and must never be called)
# ---------------------------------------------------------------------------


class FakeExchangeSession:
    """Serves only the LoveFood exchange endpoint; records every URL."""

    def __init__(self):
        self.calls = 0
        self.urls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls += 1
        self.urls.append(url)
        assert url.endswith("auth/exchange"), f"unexpected POST {url}"
        assert (json or {}).get("UniopenMemberToken")
        token = f"access-{self.calls}"
        refresh = f"refresh-{self.calls}"

        class Resp:
            ok = True
            status_code = 200

            def json(self):
                return {
                    "isSuccess": True,
                    "message": "success",
                    "element": {
                        "AccessToken": token,
                        "RefreshToken": refresh,
                    },
                }

        return Resp()


def _set_local_mall_credentials(monkeypatch):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", "test-mall-key")
    monkeypatch.setenv("DUSKDEAL_711_MID", "member-1")
    monkeypatch.setenv("DUSKDEAL_711_GID", "group-1")


def test_exchange_token_disk_cached_across_processes(monkeypatch, tmp_path):
    from adapters.seven_eleven_tw import auth

    # Isolate ./mall.env auto-loading (repo root has one) like the
    # seven-eleven test fixture does.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for var in (
        "DUSKDEAL_711_MALL_KEY", "DUSKDEAL_711_MID", "DUSKDEAL_711_GID",
        "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "DUSKDEAL_711_REFRESH_TOKEN",
        "DUSKDEAL_711_ACCESS_TOKEN", "MALL_KEY", "MID", "GID",
    ):
        monkeypatch.delenv(var, raising=False)
    _set_local_mall_credentials(monkeypatch)
    # A stale broker URL must be ignored: local exchange is the only path.
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    first = FakeExchangeSession()
    token = auth.get_access_token(first)
    assert token == "access-1"
    assert first.calls == 1
    assert all("broker.example.com" not in url for url in first.urls)

    # Simulate a new process: only the in-process cache is cleared.  The
    # disk-cached token (keyed by the local credential source) is reused
    # with no new exchange request.
    auth._CACHE.update(
        access_token=None, refresh_token=None, expires_at=0.0, member_key=None
    )
    second = FakeExchangeSession()
    assert auth.get_access_token(second) == token
    assert second.calls == 0

    token_files = [
        p for p in cache.cache_dir().glob("*.json")
        if stat.S_IMODE(os.stat(p).st_mode) == 0o600
    ]
    assert token_files, "access token must be persisted with 600 permissions"


def test_concurrent_exchange_token_fetch_is_deduplicated(monkeypatch, tmp_path):
    """Cold-cache parallel search spawns concurrent token fetches; the
    exchange endpoint must see exactly one request (double-checked
    locking)."""
    import threading

    from adapters.seven_eleven_tw import auth

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for var in (
        "DUSKDEAL_711_MALL_KEY", "DUSKDEAL_711_MID", "DUSKDEAL_711_GID",
        "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "DUSKDEAL_711_REFRESH_TOKEN",
        "DUSKDEAL_711_ACCESS_TOKEN", "MALL_KEY", "MID", "GID",
    ):
        monkeypatch.delenv(var, raising=False)
    _set_local_mall_credentials(monkeypatch)
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "https://broker.example.com")
    auth.invalidate_cached_token()

    class SlowExchangeSession:
        def __init__(self):
            self.calls = 0
            self.active = 0
            self.max_active = 0
            self._lock = threading.Lock()

        def post(self, url, json=None, headers=None, timeout=None):
            assert url.endswith("auth/exchange"), f"unexpected POST {url}"
            assert (json or {}).get("UniopenMemberToken")
            with self._lock:
                self.calls += 1
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                n = self.calls
            time.sleep(0.05)
            with self._lock:
                self.active -= 1

            class Resp:
                ok = True
                status_code = 200

                def json(self):
                    return {
                        "isSuccess": True,
                        "message": "success",
                        "element": {
                            "AccessToken": f"access-{n}",
                            "RefreshToken": f"refresh-{n}",
                        },
                    }

            return Resp()

    session = SlowExchangeSession()
    results: list[str] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(auth.get_access_token(session))
        except BaseException as exc:  # noqa: BLE001 - collected for assert
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == []
    assert session.calls == 1, f"exchange fetched {session.calls} times"
    assert session.max_active == 1
    assert set(results) == {"access-1"}


def test_exchange_retries_generated_token_after_already_used(monkeypatch, tmp_path):
    """Generated mid_v tokens are deterministic per-second; an exchange
    rejected as already-used succeeds when regenerated a second later."""
    from adapters.seven_eleven_tw import auth

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for var in (
        "DUSKDEAL_711_MALL_KEY", "DUSKDEAL_711_MID", "DUSKDEAL_711_GID",
        "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN", "DUSKDEAL_711_REFRESH_TOKEN",
        "DUSKDEAL_711_ACCESS_TOKEN", "MALL_KEY", "MID", "GID",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "")
    auth.invalidate_cached_token()

    tokens = iter(["generated-1", "generated-2"])
    monkeypatch.setattr(auth, "_resolve_member_token", lambda: next(tokens))
    monkeypatch.setattr(auth, "_wait_for_next_second", lambda: None)

    class FakeExchange:
        def __init__(self):
            self.calls = 0
            self.seen_tokens = []

        def post(self, url, json=None, headers=None, timeout=None):
            self.calls += 1
            self.seen_tokens.append((json or {}).get("UniopenMemberToken"))
            n = self.calls

            class Resp:
                ok = n > 1
                status_code = 200 if n > 1 else 401

                def json(self):
                    if n == 1:
                        return {"message": "uniopen 會員 token 已被使用"}
                    return {"isSuccess": True, "element": {
                        "AccessToken": "access-2",
                        "RefreshToken": "refresh-2",
                    }}

            return Resp()

    session = FakeExchange()
    assert auth.exchange_member_token(session) == "access-2"
    assert session.seen_tokens == ["generated-1", "generated-2"]


def test_seven_search_merge_failure_surfaces_warning(monkeypatch):
    """Nearby-summary failure must not silently degrade to null stock
    fields: the search result carries a warning (CLI surfaces it)."""
    from adapters.seven_eleven_tw import stock as seven_stock

    monkeypatch.setattr(seven_stock, "has_live_credentials", lambda: True)
    monkeypatch.setattr(
        seven_stock, "stores_by_keyword",
        lambda keyword, **kw: [{
            "store_id": "262400", "name": "鹽埕",
            "address": "高雄市鹽埕區大仁路137號",
            "latitude": 22.62598, "longitude": 120.283281,
            "chain": "seven-eleven-tw",
        }],
    )

    def boom(*a, **kw):
        raise seven_stock.SevenElevenError("token broker request failed (502)")

    monkeypatch.setattr(seven_stock, "_nearby_stock_live", boom)
    hits = seven_stock.search_stores(
        "鹽埕", 22.6247842, 120.2847437, session=object()
    )
    assert hits[0]["total_qty"] is None  # directory hit still returned
    warnings = getattr(hits, "warnings", [])
    assert warnings and "502" in warnings[0]


# ---------------------------------------------------------------------------
# CLI wiring: --no-cache flag + doctor cache check
# ---------------------------------------------------------------------------


def test_no_cache_flag_disables_cache_during_command(monkeypatch):
    from cli import nearby as nearby_cli
    from cli.main import main

    seen = {}

    def fake_run(args):
        seen["enabled"] = cache.enabled()
        return 0

    monkeypatch.setattr(nearby_cli, "run", fake_run)
    assert main([
        "nearby", "--lat", "25", "--lng", "121", "--no-cache",
    ]) == 0
    assert seen["enabled"] is False
    assert cache.enabled() is True  # restored after the command


@pytest.mark.parametrize("argv", [
    ["nearby", "--no-cache"],
    ["search", "x", "--no-cache"],
    ["store", "family-mart-tw", "022915", "--no-cache"],
])
def test_no_cache_flag_parsed(argv):
    from cli.main import build_parser

    args = build_parser().parse_args(argv)
    assert args.no_cache is True


def test_doctor_reports_cache(capsys, monkeypatch):
    from cli.main import main

    cache.write_entry("x", "doctor-ns", {"v": 1})
    assert main(["doctor"]) == 0
    data = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in data["checks"]}
    assert checks["cache"]["status"] == "ok"
    assert "1 entries" in checks["cache"]["detail"]
