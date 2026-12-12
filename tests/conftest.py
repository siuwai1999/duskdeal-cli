"""Shared test isolation: every test gets a throwaway on-disk cache dir."""

from __future__ import annotations

import pytest

from adapters import cache as disk_cache


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("DUSKDEAL_CACHE_DIR", str(tmp_path / "duskdeal-cache"))
    monkeypatch.delenv("DUSKDEAL_NO_CACHE", raising=False)
    disk_cache.set_enabled(None)
    yield
    disk_cache.set_enabled(None)
