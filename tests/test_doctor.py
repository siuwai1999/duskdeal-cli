"""Tests for ``duskdeal doctor`` (offline: no --live probing)."""

import json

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
