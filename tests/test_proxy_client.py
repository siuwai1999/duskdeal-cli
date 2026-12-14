"""Proxy key resolution: env > proxy.env file > bundled default."""

from adapters.base import AdapterError
from adapters.proxy_client import DEFAULT_PROXY_KEY, proxy_get_json, proxy_headers


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DUSKDEAL_PROXY_KEY", raising=False)
    monkeypatch.delenv("DUSKDEAL_PROXY_KEY_FILE", raising=False)


def _write_home_proxy_env(tmp_path, value="file-key"):
    path = tmp_path / ".config" / "duskdeal" / "proxy.env"
    path.parent.mkdir(parents=True)
    path.write_text(f"export DUSKDEAL_PROXY_KEY='{value}'\n", encoding="utf-8")
    return path


def test_proxy_key_from_home_proxy_env_file(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    _write_home_proxy_env(tmp_path)
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": "file-key"}


def test_proxy_key_env_wins_over_file(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    _write_home_proxy_env(tmp_path)
    monkeypatch.setenv("DUSKDEAL_PROXY_KEY", "env-key")
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": "env-key"}


def test_proxy_key_empty_env_wins_over_file(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    _write_home_proxy_env(tmp_path)
    monkeypatch.setenv("DUSKDEAL_PROXY_KEY", "")
    assert proxy_headers() == {}


def test_proxy_key_from_explicit_key_file(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    custom = tmp_path / "custom.env"
    custom.write_text("DUSKDEAL_PROXY_KEY=custom-file-key\n", encoding="utf-8")
    monkeypatch.setenv("DUSKDEAL_PROXY_KEY_FILE", str(custom))
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": "custom-file-key"}


def test_proxy_key_falls_back_to_bundled_default(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    assert DEFAULT_PROXY_KEY
    assert proxy_headers() == {"X-Duskdeal-Proxy-Key": DEFAULT_PROXY_KEY}


class _FakeResponse:
    status_code = 502

    def json(self):
        return {"error": "upstream_non_json"}

    def raise_for_status(self):
        pass


class _FakeSession:
    def get(self, url, **kwargs):
        return _FakeResponse()


def test_worker_error_detail_surfaces_in_message(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    try:
        proxy_get_json("https://worker.example/proxy/pxmart/store", session=_FakeSession())
    except AdapterError as exc:
        assert "502" in str(exc)
        assert "upstream_non_json" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected AdapterError")
