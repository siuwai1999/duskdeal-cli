"""Tests for ``duskdeal doctor`` (offline: no --live probing)."""

import json
import subprocess
import sys
import types
from pathlib import Path

from adapters.base import adapter_from_module
from cli import doctor
from cli.main import build_parser


def test_doctor_checks(capsys, monkeypatch):
    # No bundled 711 proxy default: opt in via the single-source env var.
    monkeypatch.setenv("DUSKDEAL_711_PROXY_URL", "https://proxy.example.com")
    args = build_parser().parse_args(["doctor"])
    exit_code = args.func(args)
    data = json.loads(capsys.readouterr().out)

    assert data["command"] == "doctor"
    names = [c["name"] for c in data["checks"]]
    for expected in ("version", "python", "requests", "cryptography", "cache"):
        assert expected in names
    # The retired token-broker check is gone; credentials are reported
    # per adapter instead (the configured 711 proxy makes it ready offline).
    assert "broker" not in names
    assert "credentials:seven-eleven-tw" in names
    cred = next(c for c in data["checks"] if c["name"] == "credentials:seven-eleven-tw")
    assert cred["status"] == "ok"
    assert "proxy: available" in cred["detail"]

    crypto = next(c for c in data["checks"] if c["name"] == "cryptography")
    assert crypto["status"] in {"ok", "warn"}

    if all(c["status"] != "fail" for c in data["checks"]):
        assert exit_code == 0
        assert data["ok"] is True


def _live_check(capsys):
    data = json.loads(capsys.readouterr().out)
    return data, next(c for c in data["checks"] if c["name"] == "live")


def _checks(capsys):
    return json.loads(capsys.readouterr().out)["checks"]


class _FakeAdapter:
    """Legacy/plain fake: no ``credential_status`` hook, no ``chain``."""

    def __init__(self, *, fail=False):
        self._fail = fail

    def nearby(self, lat, lng, limit=1):
        if self._fail:
            raise RuntimeError("probe failed")
        return ([], [])


class _FakeCredentialAdapter:
    """Fake adapter exposing a ``credential_status`` hook + mode surface."""

    chain = "fake-chain"

    def __init__(self, status, *, declared=("login", "proxy"), available=("login",)):
        self._status = status
        self.modes = tuple(declared)
        self._available = set(available)

    def credential_status(self):
        return dict(self._status)

    def mode_available(self, mode):
        return str(mode) in self._available

    def nearby(self, lat, lng, limit=1):
        return ([], [])


class _MustNotProbeAdapter:
    chain = "exploding-chain"

    def nearby(self, lat, lng, limit=1):
        raise AssertionError("adapters must not be probed for invalid coordinates")


def test_doctor_reports_adapter_mode_summary_from_hook(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry,
        "all_adapters",
        lambda: [
            _FakeCredentialAdapter(
                {"live_ready": True, "detail": "fake chain ready"},
                declared=("login", "proxy"),
                available=("login",),
            )
        ],
    )

    args = types.SimpleNamespace(live=False, lat=25.033, lng=121.565)
    exit_code = doctor.run(args)
    checks = _checks(capsys)

    cred = next(c for c in checks if c["name"] == "credentials:fake-chain")
    assert cred["status"] == "ok"
    # Generic mode summary (direct/login/proxy availability).
    assert "direct: unavailable" in cred["detail"]
    assert "login: available" in cred["detail"]
    assert "proxy: unavailable" in cred["detail"]
    # Hook-provided message is passed through.
    assert "fake chain ready" in cred["detail"]
    assert not any(c["name"] == "broker" for c in checks)
    assert exit_code == 0


def test_doctor_warns_when_hook_reports_no_available_mode(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry,
        "all_adapters",
        lambda: [
            _FakeCredentialAdapter(
                {"live_ready": False, "detail": "fake chain not configured"},
                declared=("login", "proxy"),
                available=(),
            )
        ],
    )

    args = types.SimpleNamespace(live=False, lat=25.033, lng=121.565)
    doctor.run(args)
    checks = _checks(capsys)

    cred = next(c for c in checks if c["name"] == "credentials:fake-chain")
    assert cred["status"] == "warn"
    assert "login: unavailable" in cred["detail"]
    assert "proxy: unavailable" in cred["detail"]
    assert "fake chain not configured" in cred["detail"]


def test_doctor_skips_adapter_without_credential_hook_offline(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry, "all_adapters", lambda: [_FakeAdapter(), _FakeAdapter()]
    )

    args = types.SimpleNamespace(live=False, lat=25.033, lng=121.565)
    exit_code = doctor.run(args)
    checks = _checks(capsys)

    assert not any(c["name"].startswith("credentials:") for c in checks)
    assert not any(c["name"] == "broker" for c in checks)
    assert exit_code == 0


def test_doctor_live_probe_still_runs_for_hookless_adapters(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry, "all_adapters", lambda: [_FakeAdapter(), _FakeAdapter()]
    )

    args = types.SimpleNamespace(live=True, lat=25.033, lng=121.565)
    doctor.run(args)
    checks = _checks(capsys)

    live = next(c for c in checks if c["name"] == "live")
    assert live["status"] == "ok"
    assert "2/2 adapters responded" in live["detail"]


def test_adapter_credential_status_forwards_to_stock_hook():
    stock = types.SimpleNamespace(
        CHAIN="fake-stock",
        credential_status=lambda: {"live_ready": True},
    )
    assert adapter_from_module(stock).credential_status() == {"live_ready": True}

    plain = types.SimpleNamespace(CHAIN="plain-stock")
    assert adapter_from_module(plain).credential_status() is None


def test_seven_eleven_stock_credential_status_drops_token_broker():
    from adapters.seven_eleven_tw import auth, stock

    status = stock.credential_status()
    assert "token_broker" not in status
    assert "token_broker" not in auth.credential_status()
    assert status["live_ready"] == stock.has_live_credentials()
    assert not hasattr(auth, "get_token_broker_url")


def test_doctor_module_does_not_import_seven_eleven():
    source = Path(doctor.__file__).read_text(encoding="utf-8")
    assert "seven_eleven" not in source
    assert "7-ELEVEN" not in source
    assert "token_broker" not in source
    assert "get_token_broker_url" not in source

    # Importing cli.doctor alone must not pull in the 711 adapter stack.
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import cli.doctor; "
            "assert 'adapters.seven_eleven_tw.auth' not in sys.modules, "
            "[m for m in sys.modules if 'seven_eleven' in m]; "
            "assert 'adapters.seven_eleven_tw.stock' not in sys.modules; "
            "print('ok')",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_doctor_live_invalid_coordinates(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry, "all_adapters", lambda: [_MustNotProbeAdapter()]
    )

    args = types.SimpleNamespace(live=True, lat=999, lng=999)
    exit_code = doctor.run(args)
    data, live = _live_check(capsys)

    assert exit_code == 1
    assert data["ok"] is False
    assert live["status"] == "fail"
    assert "invalid coordinates" in live["detail"]


def test_doctor_live_partial_failure(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry,
        "all_adapters",
        lambda: [_FakeAdapter(), _FakeAdapter(fail=True)],
    )

    args = types.SimpleNamespace(live=True, lat=25.033, lng=121.565)
    exit_code = doctor.run(args)
    data, live = _live_check(capsys)

    assert exit_code == 1
    assert data["ok"] is False
    assert live["status"] == "fail"
    assert "1/2 adapters responded (all must respond)" in live["detail"]


def test_doctor_live_all_adapters_succeed(capsys, monkeypatch):
    monkeypatch.setattr(
        doctor.registry,
        "all_adapters",
        lambda: [_FakeAdapter(), _FakeAdapter()],
    )

    args = types.SimpleNamespace(live=True, lat=25.033, lng=121.565)
    doctor.run(args)
    _data, live = _live_check(capsys)

    assert live["status"] == "ok"
    assert "2/2 adapters responded" in live["detail"]
