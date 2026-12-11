"""``duskdeal setup`` tests: one-time credential import, no decompilation."""

from __future__ import annotations

import base64
import io
import json

import pytest

from adapters.seven_eleven_tw import auth
from cli.main import main

TEST_KEY = "test-mall-key-for-setup"
TEST_MID = "m" * 32
TEST_GID = "G" + "1" * 16

_ENV_VARS = [
    "DUSKDEAL_711_MALL_KEY",
    "DUSKDEAL_711_MID",
    "DUSKDEAL_711_GID",
    "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN",
    "DUSKDEAL_711_REFRESH_TOKEN",
    "DUSKDEAL_711_ACCESS_TOKEN",
    "DUSKDEAL_711_LOCAL_SP_KEY",
    "DUSKDEAL_CREDENTIALS_FILE",
    "MALL_KEY",
    "MID",
    "GID",
]


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DUSKDEAL_711_TOKEN_URL", "")
    monkeypatch.chdir(tmp_path)
    auth.invalidate_cached_token()
    yield
    auth.invalidate_cached_token()


def make_mid_v() -> str:
    return auth._generate_mid_v(TEST_KEY, TEST_MID, TEST_GID)


def test_import_from_mid_v(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", TEST_KEY)
    out = tmp_path / "mall.env"

    assert main(["setup", "import", "--mid-v", make_mid_v(), "--out", str(out)]) == 0

    content = out.read_text()
    assert TEST_MID in content
    assert TEST_GID in content
    result = json.loads(capsys.readouterr().out)
    assert result["mid_length"] == len(TEST_MID)
    assert result["gid_length"] == len(TEST_GID)
    assert TEST_MID not in capsys.readouterr().out


def test_import_from_har(monkeypatch, tmp_path):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", TEST_KEY)
    har_path = tmp_path / "capture.har"
    har_path.write_text(
        json.dumps(
            {
                "log": {
                    "entries": [
                        {
                            "request": {
                                "url": "https://lovefood.openpoint.com.tw/home"
                                f"?mid_v={make_mid_v()}&appver=5.76.0"
                            },
                            "response": {"status": 200, "content": {"text": "{}"}},
                        }
                    ]
                }
            }
        )
    )
    out = tmp_path / "mall.env"

    assert main(["setup", "import", "--har", str(har_path), "--out", str(out)]) == 0
    assert TEST_MID in out.read_text()


def test_import_from_access_token(tmp_path):
    def enc(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    jwt = (
        f"{enc({'alg': 'RS256'})}."
        f"{enc({'member_identifier': TEST_MID, 'group_member_identifier': TEST_GID, 'exp': 9999999999})}."
        "sig"
    )
    out = tmp_path / "mall.env"

    assert main(["setup", "import", "--access-token", jwt, "--out", str(out)]) == 0
    content = out.read_text()
    assert TEST_MID in content and TEST_GID in content


def test_import_refuses_overwrite_without_force(monkeypatch, tmp_path):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", TEST_KEY)
    out = tmp_path / "mall.env"
    assert main(["setup", "import", "--mid-v", make_mid_v(), "--out", str(out)]) == 0
    assert main(["setup", "import", "--mid-v", make_mid_v(), "--out", str(out)]) == 2
    assert (
        main(
            ["setup", "import", "--mid-v", make_mid_v(), "--out", str(out), "--force"]
        )
        == 0
    )


def test_setup_show_reports_lengths_only(monkeypatch, capsys):
    monkeypatch.setenv("DUSKDEAL_711_MALL_KEY", TEST_KEY)
    monkeypatch.setenv("DUSKDEAL_711_MID", TEST_MID)
    monkeypatch.setenv("DUSKDEAL_711_GID", TEST_GID)

    assert main(["setup", "show"]) == 0
    stdout = capsys.readouterr().out
    result = json.loads(stdout)
    assert result["credentials"]["mid"] == {
        "configured": True,
        "source": "environment",
        "length": len(TEST_MID),
    }
    assert result["credentials"]["live_ready"] is True
    assert TEST_MID not in stdout and TEST_GID not in stdout and TEST_KEY not in stdout


def encode_stored(plain: str, key: str) -> str:
    """Replicate the app's na.tb.e stored-value encoding."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    kb = key.encode("utf-8")
    aes_key = kb[:32].ljust(32, b"\x00")
    iv = kb[:16].ljust(16, b"\x00")
    inner = base64.b64encode(plain.encode("utf-16-le"))
    padder = padding.PKCS7(128).padder()
    padded = padder.update(inner) + padder.finalize()
    encryptor = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
    ct = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ct).decode()


def make_prefs_texts(key: str) -> dict[str, str]:
    return {
        f"{auth._PREFS_FILE_MID}.xml": (
            f'<map><string name="{auth._PREFS_KEY_MID}">'
            f"{encode_stored(TEST_MID, key)}</string></map>"
        ),
        f"{auth._PREFS_FILE_GID}.xml": (
            f'<map><string name="{auth._PREFS_KEY_GID}">'
            f"{encode_stored(TEST_GID, key)}</string></map>"
        ),
    }


def test_decode_stored_value_roundtrip():
    stored = encode_stored(TEST_MID, "unit-test-sp-key")
    assert auth.decode_stored_value(stored, "unit-test-sp-key") == TEST_MID


def test_import_from_prefs_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("DUSKDEAL_711_LOCAL_SP_KEY", "unit-test-sp-key")
    prefs_dir = tmp_path / "shared_prefs"
    prefs_dir.mkdir()
    for name, text in make_prefs_texts("unit-test-sp-key").items():
        (prefs_dir / name).write_text(text)
    out = tmp_path / "mall.env"

    assert (
        main(["setup", "import", "--prefs", str(prefs_dir), "--out", str(out)]) == 0
    )
    content = out.read_text()
    assert TEST_MID in content and TEST_GID in content


def test_import_from_device(monkeypatch, tmp_path):
    import cli.setup_cmd as setup_cmd

    monkeypatch.setenv("DUSKDEAL_711_LOCAL_SP_KEY", "unit-test-sp-key")
    monkeypatch.setattr(
        setup_cmd, "_read_device_prefs", lambda: make_prefs_texts("unit-test-sp-key")
    )
    out = tmp_path / "mall.env"

    assert main(["setup", "import", "--from-device", "--out", str(out)]) == 0
    content = out.read_text()
    assert TEST_MID in content and TEST_GID in content


def test_import_from_manual_mid_gid(tmp_path):
    out = tmp_path / "mall.env"
    assert (
        main(
            [
                "setup",
                "import",
                "--mid",
                TEST_MID,
                "--gid",
                TEST_GID,
                "--out",
                str(out),
            ]
        )
        == 0
    )
    content = out.read_text()
    assert TEST_MID in content and TEST_GID in content


def test_mall_env_autoload(tmp_path):
    (tmp_path / "mall.env").write_text(
        f"export DUSKDEAL_711_MALL_KEY='{TEST_KEY}'\n"
        f"export DUSKDEAL_711_MID='{TEST_MID}'\n"
        f"export DUSKDEAL_711_GID='{TEST_GID}'\n"
    )

    credentials = auth.get_credentials()
    assert credentials == {"mall_key": TEST_KEY, "mid": TEST_MID, "gid": TEST_GID}
    assert auth.has_live_credentials() is True


class FakeResp:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text or json.dumps(payload or {})
        self.status_code = 200

    def json(self):
        return self._payload


class FakeWebSession:
    def __init__(self):
        self.headers = {}

    def post(self, url, data=None, timeout=None, **kwargs):
        if url.endswith("/getCaptcha"):
            return FakeResp(
                {
                    "codeId": "200",
                    "imgInfo": base64.b64encode(b"\xff\xd8fakejpeg").decode(),
                }
            )
        if url.endswith("/ajax/login/validate"):
            assert data["mobile"] == "0912345678"
            assert data["verify"] == "AB12"
            assert data["passwd"] == base64.b64encode(b"DummyPass1!").decode()
            return FakeResp({"codeId": "200"})
        if "resend-sms-code" in url:
            return FakeResp({"codeId": "200"})
        if url.endswith("/ajax/login/doLogin"):
            assert data["smsCode"] == "654321"
            return FakeResp({"codeId": "200"})
        raise AssertionError(url)

    def get(self, url, timeout=None, allow_redirects=True, **kwargs):
        assert url.endswith("/account/info")
        html = (
            f'<script>var x={{"member_identifier":"{TEST_MID}"}};</script>'
            f"<span>GID12345678901234</span>"
        )
        return FakeResp(text=html)


def test_setup_login_end_to_end(monkeypatch, tmp_path, capsys):
    import cli.setup_cmd as setup_cmd

    fake = FakeWebSession()
    monkeypatch.setattr(setup_cmd.requests, "Session", lambda: fake)
    monkeypatch.setattr(setup_cmd.getpass, "getpass", lambda prompt="", stream=None: "DummyPass1!")
    monkeypatch.setattr(setup_cmd, "_open_image", lambda path: None)
    monkeypatch.setattr(
        setup_cmd, "_validate_via_exchange", lambda key, mid, gid: gid
    )
    monkeypatch.setattr("sys.stdin", io.StringIO("AB12\n654321\n"))
    out = tmp_path / "mall.env"

    assert (
        main(
            ["setup", "login", "--mobile", "0912345678", "--out", str(out)]
        )
        == 0
    )
    content = out.read_text()
    assert TEST_MID in content
    assert "GID12345678901234" in content
    result = json.loads(capsys.readouterr().out)
    assert result["action"] == "login"
    assert result["mid_length"] == len(TEST_MID)
