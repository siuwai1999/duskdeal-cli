"""Tests for ``duskdeal doctor`` (offline: no --live probing)."""

import json
import types

from cli import doctor
from cli.main import build_parser


def test_doctor_checks(capsys):
    args = build_parser().parse_args(["doctor"])
    exit_code = args.func(args)
    data = json.loads(capsys.readouterr().out)

    assert data["command"] == "doctor"
    names = [c["name"] for c in data["checks"]]
    for expected in ("version", "python", "requests", "cryptography", "broker"):
        assert expected in names

    crypto = next(c for c in data["checks"] if c["name"] == "cryptography")
    assert crypto["status"] in {"ok", "warn"}

    if all(c["status"] != "fail" for c in data["checks"]):
        assert exit_code == 0
        assert data["ok"] is True


def _live_check(capsys):
    data = json.loads(capsys.readouterr().out)
    return data, next(c for c in data["checks"] if c["name"] == "live")


class _FakeAdapter:
    def __init__(self, *, fail=False):
        self._fail = fail

    def nearby(self, lat, lng, limit=1):
        if self._fail:
            raise RuntimeError("probe failed")
        return ([], [])


def test_doctor_live_invalid_coordinates(capsys, monkeypatch):
    def _must_not_probe():
        raise AssertionError("adapters must not be probed for invalid coordinates")

    monkeypatch.setattr(doctor.registry, "all_adapters", _must_not_probe)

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
