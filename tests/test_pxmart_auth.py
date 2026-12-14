"""Tests for PX Mart interactive login (adapters.pxmart_tw.auth).

All credentials, phone numbers and tokens here are synthetic.
"""

import base64
import json
import os

import pytest
import requests

from adapters.pxmart_tw import auth as pxmart_auth
from adapters.pxmart_tw import stock as pxmart_stock


def _jwt(channel="APP"):
    def seg(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    header = seg({"alg": "HS256"})
    payload = seg({"iss": f"0900000000|1797000000000|{channel}", "iat": 1797000000})
    return f"{header}.{payload}.fakesignature"


class FakeResponse:
    status_code = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, payload):
        self._payload = payload
        self.text = json.dumps(payload)

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    """Route login POSTs by path suffix; notification GET always OK."""

    def __init__(self, routes):
        self.routes = routes
        self.posts = []
        self.gets = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.posts.append((url, data, headers, timeout))
        path = url.rstrip("/").split("/")[-1]
        return FakeResponse(self.routes[path])

    def get(self, url, headers=None, timeout=None):
        self.gets.append((url, headers))
        return FakeResponse({"code": 0, "message": "success", "result": {"id": 1}})


def _ok(data):
    return {"status": {"code": 0, "message": "SUCCESS"}, "data": data, "success": True}


def _routes(token=None):
    return {
        "checkMobile": _ok(True),
        "checkDevice": _ok(True),
        "smsValid": _ok("0900000000"),
        "login": _ok({
            "memberCode": "M000000000000000000",
            "phoneNumber": "0900000000",
            "token": token or _jwt(),
            "countryCode": 886,
            "appMode": 1,
        }),
    }


def _prompts(calls):
    def prompt(text=""):
        calls.append(text)
        if text.startswith("Mobile"):
            return "0900000000"
        return "654321"

    def password_prompt(text=""):
        calls.append(text)
        return "testpass1"

    return prompt, password_prompt


def test_encrypt_decrypt_roundtrip():
    for plain in ["", "x", "1234567890", "12345678901", '{"a":"' + "y" * 200 + '"}']:
        assert pxmart_auth._decrypt_payload(pxmart_auth._encrypt_payload(plain)) == plain


def test_encrypt_payload_is_url_encoded(monkeypatch):
    # Deterministic random blocks so the ciphertext is stable: the
    # wire form must be URL-encoded base64 (no raw '+', '/' or '=';
    # those appear only as %2B/%2F/%3D), matching URLEncoder.encode.
    monkeypatch.setattr(
        pxmart_auth.secrets, "token_bytes", lambda n: bytes(range(n))
    )
    plain = '{"phoneNumber":"0900000000","countryCode":"886"}'
    encoded = pxmart_auth._encrypt_payload(plain)
    assert "+" not in encoded and "/" not in encoded and "=" not in encoded
    assert "%3D" in encoded  # base64 padding is percent-encoded
    assert pxmart_auth._decrypt_payload(encoded) == plain


def test_login_interactive_full_flow(tmp_path):
    device_id = "12345678-1234-5678-1234-567812345678"
    session = FakeSession(_routes())
    calls = []
    prompt, password_prompt = _prompts(calls)
    out = tmp_path / "pxmart.env"

    log_file = tmp_path / "login.log"
    result = pxmart_auth.login_interactive(
        session=session,
        prompt=prompt,
        password_prompt=password_prompt,
        out_path=out,
        device_id=device_id,
        log_path=log_file,
    )

    # Request order matches the app: checkMobile -> checkDevice ->
    # smsValid -> login, then one notification validation GET.
    assert [u.rsplit("/", 1)[-1] for u, _d, _h, _t in session.posts] == [
        "checkMobile", "checkDevice", "smsValid", "login",
    ]
    assert len(session.gets) == 1
    # Login gets the longer timeout budget; the check* calls keep 20s.
    assert [p[3] for p in session.posts] == [20, 20, 20, 60]

    bodies = [
        json.loads(pxmart_auth._decrypt_payload(data))
        for _u, data, _h, _t in session.posts
    ]
    assert bodies[0] == {"phoneNumber": "0900000000", "countryCode": "886"}
    assert bodies[1] == {
        "countryCode": "886",
        "deviceId": device_id,
        "devicePlatform": "aos",
        "password": "testpass1",
        "phoneNumber": "0900000000",
        "touchToken": "",
    }
    assert bodies[2] == {
        "phoneNumber": "0900000000", "validCode": "654321", "countryCode": "886",
    }
    login_body = dict(bodies[3])
    push_token = login_body.pop("pushToken")
    assert [len(s) for s in push_token.split(":")] == [22, 119]
    assert login_body == {
        "authCode": "654321",
        "countryCode": "886",
        "deviceId": device_id,
        "devicePlatform": "aos",
        "password": "testpass1",
        "phoneNumber": "0900000000",
    }

    for _u, _d, headers, _t in session.posts:
        assert headers["deviceid"] == device_id
        assert headers["token"] == ""
        assert headers["membercode"] == ""
        assert headers["appversion"] == "8.1.5"
        assert headers["Content-Type"] == "text/plain; charset=UTF-8"
        assert headers["User-Agent"].startswith("PxPay/8.1.5 (")
    assert session.gets[0][1]["token"] == _jwt()

    # Token file written privately; result metadata carries no token.
    assert result["token_length"] == len(_jwt())
    assert result["device_id"] == device_id
    assert "token" not in result
    content = out.read_text(encoding="utf-8")
    assert f"export DUSKDEAL_PXMART_TOKEN='{_jwt()}'" in content
    if os.name == "posix":
        assert out.stat().st_mode & 0o777 == 0o600

    # One log file holds every step, flushed per record, with all
    # credentials/PII redacted (bodies are the encrypted wire form).
    assert result["log"] == str(log_file)
    log_text = log_file.read_text(encoding="utf-8")
    for step in ("checkMobile", "checkDevice", "smsValid", "login", "validateToken"):
        assert f'"step": "{step}"' in log_text
    assert "testpass1" not in log_text
    assert "654321" not in log_text
    assert _jwt() not in log_text
    assert "0900000000" not in log_text
    assert "<redacted len=" in log_text


def test_generate_push_token_format():
    token = pxmart_auth._generate_push_token()
    assert len(token) == 142
    assert [len(s) for s in token.split(":")] == [22, 119]
    assert pxmart_auth._generate_push_token() != token


def test_device_id_is_persisted_and_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DUSKDEAL_PXMART_DEVICE_ID", raising=False)
    first = pxmart_auth._load_or_create_device_id()
    second = pxmart_auth._load_or_create_device_id()
    assert first == second and len(first) == 36
    persisted = tmp_path / ".config" / "duskdeal" / "pxmart-device-id"
    assert persisted.read_text(encoding="utf-8") == first


def test_login_rejects_non_member_without_password_prompt(tmp_path):
    routes = _routes()
    routes["checkMobile"] = _ok(False)
    session = FakeSession(routes)
    calls = []
    prompt, password_prompt = _prompts(calls)

    with pytest.raises(pxmart_auth.PxMartAuthError, match="not a registered"):
        pxmart_auth.login_interactive(
            session=session, prompt=prompt, password_prompt=password_prompt,
            out_path=tmp_path / "pxmart.env", log_path=tmp_path / "login.log",
        )
    assert not any("Password" in c for c in calls)
    assert [u.rsplit("/", 1)[-1] for u, _d, _h, _t in session.posts] == ["checkMobile"]
    assert not (tmp_path / "pxmart.env").exists()


def test_login_sms_failure_writes_no_file(tmp_path):
    routes = _routes()
    routes["smsValid"] = {
        "status": {"code": 400001, "message": "資料錯誤"}, "success": False,
    }
    session = FakeSession(routes)
    prompt, password_prompt = _prompts([])

    with pytest.raises(pxmart_auth.PxMartAuthError, match="資料錯誤"):
        pxmart_auth.login_interactive(
            session=session, prompt=prompt, password_prompt=password_prompt,
            out_path=tmp_path / "pxmart.env", log_path=tmp_path / "login.log",
        )
    assert not (tmp_path / "pxmart.env").exists()
    # The failing step and the server message are in the one log file.
    assert "資料錯誤" in (tmp_path / "login.log").read_text(encoding="utf-8")


def test_login_rejects_non_app_channel_token(tmp_path):
    session = FakeSession(_routes(token=_jwt("loginJWTtoken")))
    prompt, password_prompt = _prompts([])

    with pytest.raises(pxmart_auth.PxMartAuthError, match="non-APP"):
        pxmart_auth.login_interactive(
            session=session, prompt=prompt, password_prompt=password_prompt,
            out_path=tmp_path / "pxmart.env", log_path=tmp_path / "login.log",
        )
    assert not (tmp_path / "pxmart.env").exists()


def test_login_timeout_is_logged_to_the_one_file(tmp_path):
    class TimeoutLoginSession(FakeSession):
        def post(self, url, data=None, headers=None, timeout=None):
            if url.rstrip("/").endswith("/login"):
                raise requests.Timeout("Read timed out.")
            return super().post(url, data=data, headers=headers, timeout=timeout)

    session = TimeoutLoginSession(_routes())
    prompt, password_prompt = _prompts([])
    log_file = tmp_path / "login.log"
    with pytest.raises(pxmart_auth.PxMartAuthError, match="timed out"):
        pxmart_auth.login_interactive(
            session=session, prompt=prompt, password_prompt=password_prompt,
            out_path=tmp_path / "pxmart.env", log_path=log_file,
        )
    log_text = log_file.read_text(encoding="utf-8")
    assert '"step": "login"' in log_text
    assert "timeout" in log_text
    assert "testpass1" not in log_text
    assert "654321" not in log_text


class _StockSession:
    def __init__(self):
        self.get_calls = []

    def get(self, url, headers=None, timeout=None):
        self.get_calls.append((url, headers))
        return FakeResponse({
            "code": 0, "message": "success",
            "result": {"store": [{
                "storeName": "測試店", "address": "台北市測試路1號",
                "mapX": 25.0, "mapY": 121.5, "storeNo": "000001",
                "goodsStockCount": {"fruit": 0, "fish": 0, "meat": 1,
                                     "bread": 0, "vegetable": 0, "preparedFood": 0},
                "goodsStock": {"fruit": None, "fish": None,
                               "meat": [{"itemName": "測試商品", "quantity": 1}],
                               "bread": None, "vegetable": None, "preparedFood": None},
            }]},
        })


def test_stock_token_file_fallback_and_env_precedence(tmp_path, monkeypatch):
    token_file = tmp_path / "pxmart.env"
    token_file.write_text(
        "# comment\nexport DUSKDEAL_PXMART_TOKEN='file-token'\n", encoding="utf-8"
    )
    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("DUSKDEAL_PXMART_TOKEN", raising=False)

    session = _StockSession()
    stores = pxmart_stock.nearby_stock(25.0, 121.5, session=session)
    assert [s["store_id"] for s in stores] == ["000001"]
    assert session.get_calls[0][1]["token"] == "file-token"

    monkeypatch.setenv("DUSKDEAL_PXMART_TOKEN", "env-token")
    session2 = _StockSession()
    pxmart_stock.nearby_stock(25.0, 121.5, session=session2)
    assert session2.get_calls[0][1]["token"] == "env-token"
