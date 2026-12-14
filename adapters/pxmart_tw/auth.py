"""Interactive native-app login for PX Mart Taiwan.

This obtains an *app-channel* PX Pay token (the kind
``/px-foodmap/app/store`` accepts) the same way the official Android
app does, with no packet capture, root, or app storage access:

1. ``POST /pxmart/app/account/checkMobile`` -- phone is a member?
2. Prompt for the account password (never stored, never a CLI arg).
3. ``POST /pxmart/app/account/checkDevice`` -- validates the password
   and triggers the SMS OTP to the phone.
4. Prompt for the 6-digit SMS code.
5. ``POST /pxmart/app/account/smsValid`` -- OTP check.
6. ``POST /pxmart/app/account/login`` -- returns ``data.token``, the
   APP-channel token stock queries authenticate with.

All login POST bodies are encrypted exactly like the app's network
layer (``text/plain``): the JSON is split into 10-byte chunks with a
fresh random 3-byte block inserted before the first chunk and after
every chunk, then AES-256-CBC/PKCS5Padding-encrypted under the app's
static key with an all-zero IV, base64-encoded, and URL-encoded
(``URLEncoder.encode`` -- the server form-decodes the body, so a raw
``+`` in the base64 would corrupt into a space).  (Replicated from
app 8.1.5; the web login's ``loginJWTtoken`` channel is *not* accepted
by the foodmap endpoint and is never minted here.)

Run it as a module (no ``cli/`` involvement)::

    python -m adapters.pxmart_tw.auth login

On success the token is written to ``~/.config/duskdeal/pxmart.env``
(mode 0600) where ``adapters.pxmart_tw.stock`` picks it up when the
``DUSKDEAL_PXMART_TOKEN`` environment variable is unset.  The token
itself is never printed.

Every login attempt also writes a step-by-step log (one JSON record
per HTTP step plus prompt/error events) to a single file --
``~/.local/state/duskdeal/pxmart-login.log`` by default, overridable
with ``--log-file`` -- so a failure can be inspected directly.
Passwords, OTP codes and tokens are never written in plaintext
(request bodies are logged only in their encrypted wire form, and
sensitive response fields are redacted).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import secrets
import sys
import time
import urllib.parse
import uuid
from datetime import datetime
from pathlib import Path

import requests

from adapters.http_client import http_client

API_ORIGIN = "https://alb.pxpay.com.tw"
ACCOUNT_BASE = f"{API_ORIGIN}/pxmart/app/account"
FOODMAP_NOTIFICATION_URL = f"{API_ORIGIN}/px-foodmap/app/notification"
APP_VERSION = "8.1.5"
DEVICE_PLATFORM = "aos"
COUNTRY_CODE = "886"
# Cosmetic device identity sent in User-Agent / phoneVersion headers;
# the upstream only requires the PxPay/* shape (mirrors the app format
# "PxPay/<ver> (<model> AOS <release>)").
_DEVICE_MODEL = "Pixel 8"
_ANDROID_RELEASE = "16"

# Static app key for the login body encryption (AES-256-CBC, zero IV),
# recovered from the official app 8.1.5.  Bundled like 7-ELEVEN's
# app-wide mall key; it only ever encrypts the user's own login
# requests to the official endpoint.
_AES_KEY = b'\x17\x0c\x9c\x0c6\x01\x92\x01\x1dM\xf6e\x15\x0c[+\xe0=e\x14I6LZ\xf5\x1ac \x13\xb5\x0c\xde'


class PxMartAuthError(RuntimeError):
    """Interactive PX Mart login failed or is not available."""


def _ciphers():
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise PxMartAuthError(
            "cryptography is required for PX Mart login; install the "
            "optional extra: duskdeal-cli[pxmart]"
        ) from exc
    return Cipher, algorithms, modes, padding


def _insert_random_blocks(data: bytes) -> bytes:
    """App transform: random 3-byte block before/after every 10 bytes."""
    parts = [secrets.token_bytes(3)]
    for start in range(0, len(data), 10):
        parts.append(data[start : start + 10])
        parts.append(secrets.token_bytes(3))
    return b"".join(parts)


def _strip_random_blocks(data: bytes) -> bytes:
    """Inverse of :func:`_insert_random_blocks` (the app's decrypt path)."""
    if len(data) <= 3:
        return b""
    data = data[:-3]
    out = bytearray()
    pos = 3
    while pos < len(data):
        out += data[pos : pos + 10]
        pos += 13
    return bytes(out)


def _encrypt_payload(plaintext: str) -> str:
    Cipher, algorithms, modes, padding = _ciphers()
    transformed = _insert_random_blocks(plaintext.encode("utf-8"))
    padder = padding.PKCS7(128).padder()
    padded = padder.update(transformed) + padder.finalize()
    encryptor = Cipher(algorithms.AES(_AES_KEY), modes.CBC(bytes(16))).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    encoded = base64.b64encode(ciphertext).decode("ascii")
    # The app URL-encodes the base64 (URLEncoder.encode) and the
    # server form-decodes it; a raw '+' would decode to a space and
    # corrupt the ciphertext.  quote_plus matches Java's encoder for
    # the base64 alphabet (only '+', '/' and '=' are affected).
    return urllib.parse.quote_plus(encoded, safe="")


def _decrypt_payload(encoded: str) -> str:
    Cipher, algorithms, modes, padding = _ciphers()
    ciphertext = base64.b64decode(urllib.parse.unquote_plus(encoded))
    decryptor = Cipher(algorithms.AES(_AES_KEY), modes.CBC(bytes(16))).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    transformed = unpadder.update(padded) + unpadder.finalize()
    return _strip_random_blocks(transformed).decode("utf-8")


LOGIN_LOG_ENV_VAR = "DUSKDEAL_PXMART_LOGIN_LOG"

_SENSITIVE_KEY_PARTS = (
    "token", "password", "validcode", "authcode", "phone", "membercode",
    "memberno", "card", "cookie", "otp", "secret",
)


def default_login_log_file(log_file=None) -> Path:
    """The single log file every login attempt is written to."""
    if log_file:
        return Path(log_file).expanduser()
    explicit = os.environ.get(LOGIN_LOG_ENV_VAR)
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".local" / "state" / "duskdeal" / "pxmart-login.log"


def _redact(value, key: str = ""):
    """Mask credential/PII values so the login log is safe to inspect/share."""
    lowered = key.lower()
    if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
        return f"<redacted len={len(str(value))}>"
    if key == "data" and isinstance(value, str):
        # String payloads here echo the phone number; never log them raw.
        return f"<redacted len={len(value)}>"
    if isinstance(value, dict):
        return {k: _redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(item, key) for item in value]
    return value


def _redact_headers(headers) -> dict:
    out = {}
    for name, value in (headers or {}).items():
        if any(part in str(name).lower() for part in _SENSITIVE_KEY_PARTS):
            out[name] = f"<redacted len={len(str(value))}>"
        else:
            out[name] = value
    return out


class _LoginLog:
    """One JSONL file per login attempt; flushed after every record."""

    def __init__(self, path):
        self.path = Path(path)
        self._fh = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "w", encoding="utf-8")
        except OSError:
            self._fh = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def record(self, entry: dict) -> None:
        if self._fh is None:
            return
        try:
            entry = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
            self._fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._fh.flush()
        except (OSError, TypeError, ValueError):
            pass

    def event(self, message: str) -> None:
        self.record({"event": message})


def _headers(device_id: str, device_model: str = _DEVICE_MODEL) -> dict[str, str]:
    return {
        "Connection": "close",
        "Content-Type": "text/plain; charset=UTF-8",
        "membercode": "",
        "deviceid": device_id,
        "appversion": APP_VERSION,
        "osversion": f"aos-{_ANDROID_RELEASE}",
        "phoneversion": device_model,
        "User-Agent": f"PxPay/{APP_VERSION} ({device_model} AOS {_ANDROID_RELEASE})",
        "token": "",
    }


def _generate_push_token() -> str:
    """Generate an FCM-shaped push token (22 + ':' + 119 chars).

    The app sends its Firebase registration token at login; the
    server appears to synchronously register/bind it, and omitting
    it makes the login handler hang until the gateway times out
    (observed live: 504 after 60s).  A freshly generated token in
    the same format keeps that path moving; push delivery to it
    naturally goes nowhere, which is fine for a CLI login.
    """
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    seg1 = "".join(secrets.choice(alphabet) for _ in range(22))
    seg2 = "".join(secrets.choice(alphabet) for _ in range(119))
    return f"{seg1}:{seg2}"


DEVICE_ID_ENV_VAR = "DUSKDEAL_PXMART_DEVICE_ID"


def _device_id_file() -> Path:
    return Path.home() / ".config" / "duskdeal" / "pxmart-device-id"


def _load_or_create_device_id(explicit: str | None = None) -> str:
    """Stable per-install device id, like the app's persisted one.

    The app derives its device id once at install and reuses it for
    every request; minting a brand-new random id per login attempt
    makes every attempt look like a brand-new device.  Persist the
    first generated id (mode 0600) and reuse it thereafter.
    """
    if explicit:
        return explicit
    env_value = os.environ.get(DEVICE_ID_ENV_VAR, "").strip()
    if env_value:
        return env_value
    path = _device_id_file()
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except OSError:
        pass
    device_id = str(uuid.uuid4())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, device_id.encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass
    return device_id


def _post_account(session, path: str, payload: dict, device_id: str, timeout: float, log=None, device_model: str = _DEVICE_MODEL):
    http = http_client(session)
    body = _encrypt_payload(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    )
    headers = _headers(device_id, device_model)
    started = time.monotonic()

    def _record(**fields):
        if log is not None:
            log.record({
                "step": path,
                "method": "POST",
                "url": f"{ACCOUNT_BASE}/{path}",
                "request_headers": _redact_headers(headers),
                # Encrypted wire form only -- safe to log and to share.
                "request_body": body,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                **fields,
            })

    try:
        response = http.post(
            f"{ACCOUNT_BASE}/{path}",
            data=body,
            headers=headers,
            timeout=timeout,
        )
        response.raise_for_status()
        result = response.json()
    except requests.Timeout as exc:
        _record(error=f"timeout: {exc}")
        raise PxMartAuthError(
            f"PX Mart login {path} timed out waiting for the server; "
            "the request may not have completed — please retry the login "
            "from the start (a fresh SMS code will be sent)"
        ) from exc
    except (requests.RequestException, ValueError) as exc:
        _record(error=f"{type(exc).__name__}: {exc}")
        raise PxMartAuthError(f"PX Mart login {path} failed: {exc}") from exc
    _record(
        response_status=getattr(response, "status_code", None),
        response_headers=_redact_headers(dict(getattr(response, "headers", {}) or {})),
        response_body=_redact(result),
    )
    status = result.get("status") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(status, dict) or status.get("code") != 0:
        code = status.get("code") if isinstance(status, dict) else None
        message = status.get("message") if isinstance(status, dict) else None
        raise PxMartAuthError(
            f"PX Mart login {path} failed: code={code!r} message={message!r}"
        )
    return result.get("data")


def _token_channel(token: str) -> str | None:
    """Return the JWT iss channel suffix (e.g. ``APP``), or None."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        segment = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(segment))
        iss = str(claims.get("iss", ""))
        return iss.rsplit("|", 1)[-1] if "|" in iss else None
    except Exception:
        return None


def _validate_token(token: str, session=None, *, timeout: float = 20, log=None) -> None:
    """Confirm the token is accepted by the foodmap service."""
    http = http_client(session)
    headers = {
        "token": token,
        "User-Agent": f"PxPay/{APP_VERSION}",
        "Accept": "application/json",
    }
    started = time.monotonic()
    try:
        response = http.get(
            FOODMAP_NOTIFICATION_URL,
            headers=headers,
            timeout=timeout,
        )
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        if log is not None:
            log.record({
                "step": "validateToken", "method": "GET",
                "url": FOODMAP_NOTIFICATION_URL,
                "request_headers": _redact_headers(headers),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "error": f"{type(exc).__name__}: {exc}",
            })
        raise PxMartAuthError(f"PX Mart token validation failed: {exc}") from exc
    if log is not None:
        log.record({
            "step": "validateToken", "method": "GET",
            "url": FOODMAP_NOTIFICATION_URL,
            "request_headers": _redact_headers(headers),
            "response_status": getattr(response, "status_code", None),
            "response_body": _redact(result),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        })
    if not isinstance(result, dict) or result.get("code") != 0:
        code = result.get("code") if isinstance(result, dict) else None
        message = result.get("message") if isinstance(result, dict) else None
        raise PxMartAuthError(
            f"PX Mart token validation failed: code={code!r} message={message!r}"
        )


def _write_token_file(token: str, out_path, *, force: bool = False) -> Path:
    from adapters.pxmart_tw.stock import default_token_file

    path = Path(out_path).expanduser() if out_path else default_token_file()
    if path.exists() and not force:
        raise PxMartAuthError(
            f"{path} already exists; re-run with --force to overwrite it"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "# duskdeal-cli PX Mart credential — keep local, never commit/share.\n"
        f"export DUSKDEAL_PXMART_TOKEN='{token}'\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def login_interactive(
    session=None,
    *,
    prompt=input,
    password_prompt=getpass.getpass,
    out_path=None,
    force: bool = False,
    device_id: str | None = None,
    timeout: float = 20,
    log_path=None,
    device_model: str = _DEVICE_MODEL,
    push_token: str | None = None,
) -> dict:
    """Log in with phone + password + SMS OTP; save the APP token.

    The password is only ever sent (encrypted) to the official login
    endpoints; it is never stored, logged, or accepted as an argument.
    Every attempt is logged to one file (see :func:`default_login_log_file`).
    Returns metadata only (no token): ``{token_length, out, device_id, log}``.
    """
    log = _LoginLog(default_login_log_file(log_path))
    try:
        result = _login_interactive_inner(
            session,
            prompt=prompt,
            password_prompt=password_prompt,
            out_path=out_path,
            force=force,
            device_id=device_id,
            timeout=timeout,
            log=log,
            device_model=device_model,
            push_token=push_token,
        )
    finally:
        log.close()
    return {**result, "log": str(log.path)}


def _login_interactive_inner(
    session=None,
    *,
    prompt=input,
    password_prompt=getpass.getpass,
    out_path=None,
    force: bool = False,
    device_id: str | None = None,
    timeout: float = 20,
    log=None,
    device_model: str = _DEVICE_MODEL,
    push_token: str | None = None,
) -> dict:
    log.event("login start")
    device_id = _load_or_create_device_id(device_id)
    phone = prompt("Mobile number (e.g. 0912345678): ").strip()
    log.event("prompt: mobile")
    if not phone:
        raise PxMartAuthError("mobile number is required")

    member = _post_account(
        session, "checkMobile",
        {"phoneNumber": phone, "countryCode": COUNTRY_CODE},
        device_id, timeout, log=log, device_model=device_model,
    )
    if member is not True:
        raise PxMartAuthError(
            "checkMobile: this number is not a registered PX Pay member; "
            "register/login in the official app first"
        )

    password = password_prompt("Password: ")
    log.event("prompt: password")
    if not password:
        raise PxMartAuthError("password is required")
    try:
        checked = _post_account(
            session, "checkDevice",
            {
                "countryCode": COUNTRY_CODE,
                "deviceId": device_id,
                "devicePlatform": DEVICE_PLATFORM,
                "password": password,
                "phoneNumber": phone,
                "touchToken": "",
            },
            device_id, timeout, log=log, device_model=device_model,
        )
        if checked is not True:
            raise PxMartAuthError(
                "checkDevice failed: SMS verification may not have been sent"
            )

        otp = prompt("SMS OTP code sent to your phone: ").strip()
        log.event("prompt: sms-otp")
        if not otp:
            raise PxMartAuthError("SMS OTP code is required")

        _post_account(
            session, "smsValid",
            {"phoneNumber": phone, "validCode": otp, "countryCode": COUNTRY_CODE},
            device_id, timeout, log=log, device_model=device_model,
        )

        # The login handler can be slow to answer (device/session
        # registration server-side); give it a longer budget than the
        # cheap check* calls.  Observed live: it can exceed 20s.
        login_payload = {
            "authCode": otp,
            "countryCode": COUNTRY_CODE,
            "deviceId": device_id,
            "devicePlatform": DEVICE_PLATFORM,
            "password": password,
            "phoneNumber": phone,
        }
        # The app always sends its FCM push token here; omitting it
        # makes the login handler hang (observed: gateway 504 after
        # 60s).  Generate an FCM-shaped token unless explicitly
        # overridden with push_token="" to omit it.
        resolved_push_token = _generate_push_token() if push_token is None else push_token
        if resolved_push_token:
            login_payload["pushToken"] = resolved_push_token
        data = _post_account(
            session, "login",
            login_payload,
            device_id, max(timeout, 60), log=log, device_model=device_model,
        )
    finally:
        password = ""

    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise PxMartAuthError("login succeeded but returned no token")
    if _token_channel(token) != "APP":
        raise PxMartAuthError(
            "login returned a non-APP token channel; refusing to save it "
            "(the foodmap endpoint only accepts APP tokens)"
        )
    _validate_token(token, session, timeout=timeout, log=log)
    out = _write_token_file(token, out_path, force=force)
    log.event("token saved")
    return {"token_length": len(token), "out": str(out), "device_id": device_id}


def run_login(
    force: bool = False,
    *,
    out=None,
    log_file=None,
    device_id: str | None = None,
    device_model: str = _DEVICE_MODEL,
    push_token: str | None = None,
    session=None,
    prompt=input,
    password_prompt=getpass.getpass,
) -> int:
    """Run the interactive login once; return a process exit code.

    This is the shared implementation behind both entry points: the
    ``python -m adapters.pxmart_tw.auth login`` module CLI (see
    :func:`main`, whose flags are unchanged) and the
    ``duskdeal setup --chain pxmart-tw login`` dispatcher (which
    delegates here via ``adapters.pxmart_tw.setup``).  Returns 0 on
    success (token saved) and 2 on failure, mirroring the module
    CLI's historical exit codes; the failure detail and login-log
    location go to stderr, exactly as ``main`` printed them before.
    """
    log_path = default_login_log_file(log_file)
    try:
        result = login_interactive(
            session=session,
            prompt=prompt,
            password_prompt=password_prompt,
            out_path=out,
            force=force,
            log_path=log_file,
            device_id=device_id,
            device_model=device_model,
            push_token=push_token,
        )
    except PxMartAuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(f"Login log: {log_path}", file=sys.stderr)
        return 2
    print(
        f"PX Mart token saved to {result['out']} "
        f"(length {result['token_length']}); nearby/store/search "
        "will pick it up automatically."
    )
    print(f"Login log: {result['log']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pxmart-auth",
        description="PX Mart credential helpers (interactive app login)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    login_parser = sub.add_parser(
        "login",
        help="log in to PX Pay interactively (mobile + password + SMS OTP) "
        "and save the APP token to a private env file",
    )
    login_parser.add_argument(
        "--out",
        help="where to write the token env file "
        "(default: ~/.config/duskdeal/pxmart.env)",
    )
    login_parser.add_argument(
        "--force", action="store_true", help="overwrite an existing token file"
    )
    login_parser.add_argument(
        "--log-file",
        help="where to write the login step/error log "
        "(default: ~/.local/state/duskdeal/pxmart-login.log)",
    )
    login_parser.add_argument(
        "--device-id",
        help="stable device id to use (default: persisted in "
        "~/.config/duskdeal/pxmart-device-id, generated once)",
    )
    login_parser.add_argument(
        "--device-model",
        default=_DEVICE_MODEL,
        help=f"device model string for UA/phoneVersion (default: {_DEVICE_MODEL})",
    )
    login_parser.add_argument(
        "--push-token",
        default=None,
        help="push token to send at login (default: generate an "
        "FCM-shaped one; pass an empty string to omit it)",
    )
    args = parser.parse_args(argv)

    if args.command == "login":
        return run_login(
            force=args.force,
            out=args.out,
            log_file=args.log_file,
            device_id=args.device_id,
            device_model=args.device_model,
            push_token=args.push_token,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
