"""Authentication for the 7-ELEVEN Taiwan (OPENPOINT LoveFood) API.

Token acquisition follows the current official flow (as used by the
LoveFood web frontend on ``lovefood.openpoint.com.tw``):

1. Obtain a ``UniopenMemberToken`` -- this is the ``mid_v`` value the
   OPENPOINT / 7-ELEVEN native apps generate and pass to the LoveFood
   web page as a ``?mid_v=...`` query parameter.
2. ``POST /LoveFood/api/v1/auth/exchange`` with
   ``{"UniopenMemberToken": ...}`` to receive
   ``element.AccessToken`` + ``element.RefreshToken``.
3. Call business APIs with ``Authorization: Bearer <AccessToken>``
   and renew via ``POST /LoveFood/api/v1/auth/refresh``
   (``{"RefreshToken": ...}``) when a call returns 401.

The member token can be supplied two ways:

- Directly, via ``DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN`` (e.g. a ``mid_v``
  value captured from your own app's i珍食地圖 WebView URL; a full URL
  containing ``mid_v=`` is also accepted and the parameter extracted).
- Generated from mall credentials via AES-GCM, matching the app's
  ``oa.pb.b(..., true)`` path used by ``ILoveFoodActivity``
  (verified against OPENPOINT 5.76.0: a generated token exchanges
  successfully at ``v1/auth/exchange``).
  Credentials, in order of precedence per value:
  ``DUSKDEAL_711_MALL_KEY`` / ``DUSKDEAL_711_MID`` / ``DUSKDEAL_711_GID``
  (plain ``MALL_KEY`` / ``MID`` / ``GID`` also accepted).

Account passwords are never accepted or stored: the exchange endpoint
requires the encrypted member token above, not OPENPOINT credentials.
As further sources, a previously issued RefreshToken can be supplied
via ``DUSKDEAL_711_REFRESH_TOKEN`` and renewed directly, a still
valid AccessToken via ``DUSKDEAL_711_ACCESS_TOKEN`` (both e.g. copied
from your own app traffic; access tokens are short-lived JWTs), or a
token broker URL via ``DUSKDEAL_711_TOKEN_URL`` (a maintainer-hosted
worker deployment, see ``worker/`` — the broker holds the mall
credentials and RefreshToken server-side and hands out short-lived
access tokens, so end users need no credentials at all). A broker URL
bundled with the CLI (``_DEFAULT_TOKEN_BROKER_URL``) is used only when
no local credential source is configured.
When no source is configured, :func:`has_live_credentials` returns
``False`` and callers fall back to the static store catalog.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from adapters import cache as disk_cache
from adapters.http_client import http_client

UPSTREAM_ORIGIN = "https://lovefood.openpoint.com.tw"
EXCHANGE_PATH = "/LoveFood/api/v1/auth/exchange"
REFRESH_PATH = "/LoveFood/api/v1/auth/refresh"

DEFAULT_TIMEOUT = 20

# Fallback cache lifetime for opaque (non-JWT) access tokens.
_TOKEN_CACHE_TTL_SECONDS = 60 * 60

_CACHE: dict = {
    "access_token": None,
    "refresh_token": None,
    "expires_at": 0.0,
    "member_key": None,
}

# Access tokens are also persisted on disk (mode 0600, keyed by a hash
# of the token source) so a fresh CLI process can reuse a still-valid
# token instead of paying a broker/exchange round trip every run.
_TOKEN_DISK_NAMESPACE = "seven-access-token"
_TOKEN_DISK_KEY = "access-token"

# Serializes token acquisition across threads.  Parallel callers
# (e.g. search running the directory lookup and the nearby summary
# concurrently) must not each fire a broker/exchange request on a
# cold cache: the first thread fetches under the lock, the rest
# re-check the cache inside the lock and reuse its result
# (double-checked locking).  RLock because the locked acquisition
# path itself calls the (also locked) refresh/exchange helpers.
_TOKEN_LOCK = threading.RLock()

# Identical to Friendly-Cat Worker's TOKEN_REQUEST_HEADERS.
_TOKEN_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "application/json",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Content-Type": "application/json",
}

_CREDENTIAL_ENV_VARS = {
    "mall_key": ("DUSKDEAL_711_MALL_KEY", "MALL_KEY"),
    "mid": ("DUSKDEAL_711_MID", "MID"),
    "gid": ("DUSKDEAL_711_GID", "GID"),
}

_MEMBER_TOKEN_ENV_VARS = (
    "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN",
    "UNIOPEN_MEMBER_TOKEN",
)

_REFRESH_TOKEN_ENV_VARS = (
    "DUSKDEAL_711_REFRESH_TOKEN",
    "SEVEN_ELEVEN_REFRESH_TOKEN",
)

_ACCESS_TOKEN_ENV_VARS = (
    "DUSKDEAL_711_ACCESS_TOKEN",
    "SEVEN_ELEVEN_ACCESS_TOKEN",
)

_LOCAL_SP_KEY_ENV_VARS = ("DUSKDEAL_711_LOCAL_SP_KEY",)

_TOKEN_BROKER_ENV_VARS = ("DUSKDEAL_711_TOKEN_URL",)

# Default token-broker URL bundled with the CLI, filled in by the
# maintainer after deploying worker/ (leave empty to disable).
_DEFAULT_TOKEN_BROKER_URL = "https://duskdeal-token-broker.siuwai.workers.dev"

# App SharedPreferences locations holding the encoded MID/GID
# (from tw.net.pic.m.openpoint.storage.c5: a0()/n0() via na.tb.c).
_PREFS_FILE_MID = "tw.net.pic.m.openpoint.uiux.infinity"
_PREFS_KEY_MID = "Mid_Keep_20200205"
_PREFS_FILE_GID = "tw.net.pic.m.openpoint.uiux"
_PREFS_KEY_GID = "memberGID_20191025"

# Key for decoding MID/GID stored in the app's SharedPreferences
# (StringAdapter ordinal 4, used by na.tb.c via c5.b0()). Also an
# app-wide constant refreshed by scripts/extract_mall_key.py.
_DEFAULT_LOCAL_SP_KEY = 'O@McQfTjWnZr4u7xy/B?E(H+aPdSgVp2'

# Mall key bundled with the app build (StringAdapter ordinal 15 in
# OPENPOINT 5.76.0's libapp-core-utils.so). It is the same for every
# install of that app version; `scripts/extract_mall_key.py` refreshes
# it when the app updates its native library. Per-user MID/GID are
# never bundled — they come from the environment or a local mall.env
# file (see `duskdeal setup import`).
_DEFAULT_MALL_KEY = 'ebcca305-2778-4e9c-9c2c-6d1df981f9ce'


class SevenElevenAuthError(RuntimeError):
    """The LoveFood token exchange/refresh failed or is not configured."""


def _crypto_available() -> bool:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    except ImportError:
        return False
    return True


def mall_env_files() -> list[Path]:
    """Credential files searched after real environment variables.

    Order: ``$DUSKDEAL_CREDENTIALS_FILE``, ``~/.config/duskdeal/mall.env``
    (written by ``duskdeal setup import``), then ``./mall.env``.
    """
    files = []
    explicit = os.environ.get("DUSKDEAL_CREDENTIALS_FILE")
    if explicit:
        files.append(Path(explicit).expanduser())
    files.append(Path.home() / ".config" / "duskdeal" / "mall.env")
    files.append(Path("mall.env"))
    return files


def _load_mall_env() -> dict[str, str]:
    """Parse mall.env files (``export KEY='value'`` lines); first file wins."""
    merged: dict[str, str] = {}
    for path in mall_env_files():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key and value:
                merged.setdefault(key, value)
    return merged


def _setting(*names: str) -> str | None:
    """Value from the process environment first, then mall.env files."""
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    file_values = _load_mall_env()
    for name in names:
        if file_values.get(name):
            return file_values[name]
    return None


def _setting_with_source(*names: str) -> tuple[str | None, str]:
    for name in names:
        if os.environ.get(name):
            return os.environ[name], "environment"
    file_values = _load_mall_env()
    for name in names:
        if file_values.get(name):
            return file_values[name], "mall.env"
    return None, "none"


def get_mall_key() -> str | None:
    """Mall key from env / mall.env, falling back to the bundled default."""
    return _setting(*_CREDENTIAL_ENV_VARS["mall_key"]) or (_DEFAULT_MALL_KEY or None)


def get_credentials() -> dict | None:
    """Return configured mall credentials, or None if any part is missing.

    The mall key may come from the bundled default; MID/GID must be
    supplied per-user via environment or a mall.env file.
    """
    mall_key = get_mall_key()
    mid = _setting(*_CREDENTIAL_ENV_VARS["mid"])
    gid = _setting(*_CREDENTIAL_ENV_VARS["gid"])
    if not (mall_key and mid and gid):
        return None
    return {"mall_key": mall_key, "mid": mid, "gid": gid}


def normalize_member_token(value: str) -> str:
    """Normalize a raw mid_v or a full URL containing ``mid_v=``."""
    value = value.strip().strip('"').strip("'")
    if "mid_v=" in value:
        query = urllib.parse.urlparse(value).query or value.partition("?")[2]
        parsed = urllib.parse.parse_qs(query)
        values = parsed.get("mid_v")
        if values:
            # parse_qs decodes '+' as space; the web frontend sends the
            # re-encoded form, so restore literal '+' characters.
            value = values[0].replace(" ", "+")
    return value


def get_env_member_token() -> str | None:
    """Return a directly supplied UniopenMemberToken (mid_v), if set."""
    raw = _setting(*_MEMBER_TOKEN_ENV_VARS)
    if not raw:
        return None
    return normalize_member_token(raw) or None


def get_env_refresh_token() -> str | None:
    """Return a directly supplied RefreshToken, if configured."""
    value = _setting(*_REFRESH_TOKEN_ENV_VARS)
    return value.strip() if value else None


def get_env_access_token() -> str | None:
    """Return a directly supplied (still valid) AccessToken, if set."""
    value = _setting(*_ACCESS_TOKEN_ENV_VARS)
    return value.strip() if value else None


def get_local_sp_key() -> str | None:
    """Key for decoding stored MID/GID (env / mall.env / bundled default)."""
    return _setting(*_LOCAL_SP_KEY_ENV_VARS) or (_DEFAULT_LOCAL_SP_KEY or None)


def decode_stored_value(stored: str, key: str | None = None) -> str:
    """Decode a SharedPreferences value exactly like the app's ``na.tb.c``.

    Stored form: ``Base64(AES-CBC( Base64( UTF-16LE(plaintext) ) ))``
    with key = first 32 bytes (zero-padded) and IV = first 16 bytes of
    the local-SP key string's UTF-8 bytes.
    """
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    local_key = key or get_local_sp_key()
    if not local_key:
        raise SevenElevenAuthError("no local SP key available (env, mall.env or bundled)")
    key_bytes = local_key.encode("utf-8")
    aes_key = key_bytes[:32].ljust(32, b"\x00")
    iv = key_bytes[:16].ljust(16, b"\x00")
    try:
        ciphertext = base64.b64decode(stored.strip())
        decryptor = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        pad = padded[-1]
        if not (0 < pad <= 16):
            raise ValueError("bad PKCS5 padding")
        inner_b64 = padded[:-pad]
        raw = base64.b64decode(inner_b64)
        return raw.decode("utf-16-le")
    except SevenElevenAuthError:
        raise
    except Exception as exc:
        raise SevenElevenAuthError(
            "stored MID/GID value cannot be decoded (wrong local SP key?)"
        ) from exc


def mid_gid_from_prefs(xml_texts: dict[str, str]) -> tuple[str, str]:
    """Extract and decode (MID, GID) from SharedPreferences XML texts.

    ``xml_texts`` maps a label (usually the prefs file name) to the XML
    content. Values are decoded with :func:`decode_stored_value`.
    """
    import xml.etree.ElementTree as ET

    found: dict[str, str] = {}
    for text in xml_texts.values():
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            continue
        for element in root.iter("string"):
            name = element.get("name")
            if name in (_PREFS_KEY_MID, _PREFS_KEY_GID) and element.text:
                found[name] = element.text
    if _PREFS_KEY_MID not in found or _PREFS_KEY_GID not in found:
        raise SevenElevenAuthError(
            "MID/GID entries not found in the supplied SharedPreferences (logged in?)"
        )
    return (
        decode_stored_value(found[_PREFS_KEY_MID]),
        decode_stored_value(found[_PREFS_KEY_GID]),
    )


def get_token_broker_url() -> str | None:
    """Token broker base URL from env / mall.env / bundled default.

    Setting ``DUSKDEAL_711_TOKEN_URL`` to an empty string explicitly
    disables the broker (including the bundled default).
    """
    if "DUSKDEAL_711_TOKEN_URL" in os.environ:
        return os.environ["DUSKDEAL_711_TOKEN_URL"].strip().rstrip("/") or None
    url = _setting(*_TOKEN_BROKER_ENV_VARS)
    if url:
        return url.strip().rstrip("/")
    return (_DEFAULT_TOKEN_BROKER_URL or None)


def has_live_credentials() -> bool:
    """True when a token can be obtained without the CF Worker.

    Either a member token, refresh token or access token is supplied
    directly, a token broker is configured, or mall credentials plus
    ``cryptography`` are available.
    """
    if get_env_member_token() or get_env_refresh_token() or get_env_access_token():
        return True
    if get_token_broker_url():
        return True
    return get_credentials() is not None and _crypto_available()


def _source_hash(source_key) -> str | None:
    """Hash of a token-source identity (source secrets never hit disk)."""
    if source_key is None:
        return None
    return hashlib.sha256(repr(source_key).encode("utf-8")).hexdigest()


def _persist_access_token(source_key) -> None:
    """Write the current in-process access token to the disk cache."""
    token = _CACHE.get("access_token")
    source_hash = _source_hash(source_key)
    if not token or not source_hash:
        return
    disk_cache.write_entry(
        _TOKEN_DISK_KEY,
        _TOKEN_DISK_NAMESPACE,
        {
            "source_hash": source_hash,
            "access_token": token,
            "expires_at": _CACHE.get("expires_at") or 0.0,
        },
        private=True,
    )


def _load_access_token(source_key) -> str | None:
    """Restore a still-valid disk-cached token for ``source_key``, if any."""
    source_hash = _source_hash(source_key)
    if not source_hash:
        return None
    entry = disk_cache.read_entry(_TOKEN_DISK_KEY, _TOKEN_DISK_NAMESPACE)
    if entry is None:
        return None
    payload, _fetched_at = entry
    if not isinstance(payload, dict):
        return None
    if payload.get("source_hash") != source_hash:
        return None
    expires_at = payload.get("expires_at")
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        return None
    if isinstance(expires_at, (int, float)) and time.time() < float(expires_at):
        _CACHE["access_token"] = token
        _CACHE["expires_at"] = float(expires_at)
        _CACHE["member_key"] = source_key
        return token
    return None


def invalidate_cached_token() -> None:
    with _TOKEN_LOCK:
        _CACHE.update(
            access_token=None, refresh_token=None, expires_at=0.0, member_key=None
        )
        disk_cache.delete_entry(_TOKEN_DISK_KEY, _TOKEN_DISK_NAMESPACE)


def _available_refresh_token() -> str | None:
    return _CACHE.get("refresh_token") or get_env_refresh_token()


def _local_source_key() -> tuple | None:
    """Stable identity of the locally configured token source (for caching)."""
    env_access = get_env_access_token()
    if env_access:
        return ("access", env_access)
    env_token = get_env_member_token()
    if env_token:
        return ("env", env_token)
    env_refresh = get_env_refresh_token()
    if env_refresh:
        return ("refresh", env_refresh)
    credentials = get_credentials()
    if credentials:
        return (
            "mall",
            credentials["mall_key"],
            credentials["mid"],
            credentials["gid"],
        )
    return None


def _member_source_key() -> tuple | None:
    """Local source if present, else the token broker (if configured)."""
    local = _local_source_key()
    if local is not None:
        return local
    broker_url = get_token_broker_url()
    if broker_url:
        return ("broker", broker_url)
    return None


def _fetch_broker_token(http, timeout: float, broker_url: str) -> str:
    """Fetch a short-lived access token from the maintainer token broker.

    The broker (see ``worker/``) holds the mall credentials and the
    RefreshToken server-side; it returns only a short-lived
    AccessToken, so end users need no credentials of their own.
    """
    session = http_client(http)
    try:
        response = session.post(
            f"{broker_url}/token",
            json={},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": _TOKEN_REQUEST_HEADERS["User-Agent"],
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise SevenElevenAuthError(f"token broker request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if not response.ok or not isinstance(payload, dict):
        detail = _error_detail(payload) if isinstance(payload, dict) else None
        suffix = f": {detail}" if detail else ""
        raise SevenElevenAuthError(
            f"token broker request failed ({response.status_code}){suffix}"
        )

    access_token = payload.get("access_token") or payload.get("AccessToken")
    if not isinstance(access_token, str) or not access_token:
        raise SevenElevenAuthError("token broker response has no access token")

    expires_at = payload.get("expires_at") or payload.get("expiresAt")
    if isinstance(expires_at, (int, float)):
        expires_epoch = float(expires_at) - 60
    else:
        expires_epoch = _token_expiry_epoch(access_token)

    _CACHE["access_token"] = access_token
    _CACHE["refresh_token"] = None
    _CACHE["expires_at"] = expires_epoch
    _CACHE["member_key"] = ("broker", broker_url)
    _persist_access_token(("broker", broker_url))
    return access_token


def _resolve_member_token() -> str:
    """Return the UniopenMemberToken value to send to auth/exchange."""
    env_token = get_env_member_token()
    if env_token:
        return env_token

    credentials = get_credentials()
    if credentials is None:
        raise SevenElevenAuthError(
            "7-ELEVEN live API credentials are not configured; set "
            "DUSKDEAL_711_UNIOPEN_MEMBER_TOKEN, DUSKDEAL_711_REFRESH_TOKEN, "
            "or DUSKDEAL_711_MALL_KEY, DUSKDEAL_711_MID and DUSKDEAL_711_GID"
        )
    if not _crypto_available():
        raise SevenElevenAuthError(
            "the 'cryptography' package is required to generate a "
            "7-ELEVEN member token from mall credentials; install the "
            "'seven-eleven' extra ('duskdeal-cli[seven-eleven]')"
        )
    return _generate_mid_v(
        credentials["mall_key"], credentials["mid"], credentials["gid"]
    )


def _taipei_timestamp() -> str:
    return datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y/%m/%d %H:%M:%S")


def _generate_mid_v(mall_key: str, mid: str, gid: str) -> str:
    """Generate a member token exactly like the app's ``oa.pb.b(..., true)``.

    AES-GCM with key = first 32 bytes of the mall key string
    (zero-padded), IV = first 12 bytes, base64url without padding,
    URL-encoded. Verified against OPENPOINT 5.76.0 captures.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    mall_key_bytes = mall_key.encode("utf-8")
    aes_key = mall_key_bytes[:32].ljust(32, b"\x00")
    iv = mall_key_bytes[:12].ljust(12, b"\x00")

    payload = {
        "MID_V": "",
        "TimeStamp": _taipei_timestamp(),
        "MID": mid,
        "GID": gid,
        "VCode": "",
    }
    plaintext = json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")

    encrypted = AESGCM(aes_key).encrypt(iv, plaintext, None)
    encoded = base64.urlsafe_b64encode(encrypted).rstrip(b"=").decode("ascii")
    return urllib.parse.quote(encoded, safe="")


def _token_expiry_epoch(token: str) -> float:
    """Best-effort expiry: JWT ``exp`` if present, else a 1h assumption."""
    try:
        parts = token.split(".")
        if len(parts) == 3:
            payload = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
            exp = claims.get("exp")
            if isinstance(exp, (int, float)):
                return float(exp) - 60
    except Exception:
        pass
    return time.time() + _TOKEN_CACHE_TTL_SECONDS


def _error_detail(payload) -> str | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("message"):
        return str(payload["message"])
    errors = payload.get("errors")
    if isinstance(errors, dict):
        messages = [
            str(item)
            for values in errors.values()
            for item in (values if isinstance(values, list) else [values])
        ]
        if messages:
            return "; ".join(messages)
    return None


def _post_token(path: str, body: dict, http, timeout: float, label: str) -> dict:
    session = http_client(http)
    try:
        response = session.post(
            f"{UPSTREAM_ORIGIN}{path}",
            json=body,
            headers=_TOKEN_REQUEST_HEADERS,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise SevenElevenAuthError(
            f"7-ELEVEN {label} request failed: {exc}"
        ) from exc

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if not response.ok:
        detail = _error_detail(payload)
        suffix = f": {detail}" if detail else ""
        raise SevenElevenAuthError(
            f"7-ELEVEN {label} request failed ({response.status_code}){suffix}"
        )
    if not isinstance(payload, dict):
        raise SevenElevenAuthError(f"7-ELEVEN {label} response was not an object")
    return payload


def _store_token_response(payload: dict, label: str, *, keep_refresh: bool) -> str:
    element = payload.get("element")
    detail = _error_detail(payload)
    if (
        payload.get("isSuccess") is False
        or not isinstance(element, dict)
        or not isinstance(element.get("AccessToken"), str)
        or not element.get("AccessToken")
    ):
        suffix = f": {detail}" if detail else ""
        raise SevenElevenAuthError(f"7-ELEVEN {label} failed{suffix}")

    access_token = element["AccessToken"]
    refresh_token = element.get("RefreshToken")
    if not isinstance(refresh_token, str) or not refresh_token:
        refresh_token = _CACHE["refresh_token"] if keep_refresh else None

    _CACHE["access_token"] = access_token
    _CACHE["refresh_token"] = refresh_token
    _CACHE["expires_at"] = _token_expiry_epoch(access_token)
    _persist_access_token(_member_source_key())
    return access_token


def exchange_member_token(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    member_token: str | None = None,
) -> str:
    """Exchange a UniopenMemberToken for AccessToken + RefreshToken."""
    with _TOKEN_LOCK:
        return _exchange_member_token_unlocked(
            http, timeout=timeout, member_token=member_token
        )


def _wait_for_next_second() -> None:
    """Sleep until the wall clock crosses into the next second (+buffer)."""
    time.sleep(1.0 - (time.time() % 1.0) + 0.05)


def _exchange_member_token_unlocked(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    member_token: str | None = None,
) -> str:
    # A generated mid_v is deterministic within a wall-clock second
    # (its timestamp has second precision), and the server treats
    # member tokens as single-use: two exchanges minted in the same
    # second — e.g. rapid cold-cache CLI runs — collide with
    # "already used".  Regenerating in the next second mints a fresh
    # token, so generated-token exchanges get one retry after waiting
    # for the second boundary.  Explicitly supplied tokens (captured
    # mid_v) are single-use by construction; retrying the identical
    # value cannot succeed, so they are not retried.
    generated = member_token is None and not get_env_member_token()
    for attempt in range(2):
        token = member_token if member_token is not None else _resolve_member_token()
        try:
            payload = _post_token(
                EXCHANGE_PATH,
                {"UniopenMemberToken": token},
                http,
                timeout,
                "token exchange",
            )
            access_token = _store_token_response(
                payload, "token exchange", keep_refresh=False
            )
        except SevenElevenAuthError:
            if not generated or attempt == 1:
                raise
            _wait_for_next_second()
            continue
        _CACHE["member_key"] = _member_source_key()
        return access_token
    raise SevenElevenAuthError("token exchange failed")  # pragma: no cover


def refresh_access_token(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    """Renew the access token via the cached (or env-supplied) RefreshToken."""
    with _TOKEN_LOCK:
        return _refresh_access_token_unlocked(http, timeout=timeout)


def _refresh_access_token_unlocked(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    refresh_token = _available_refresh_token()
    if not refresh_token:
        raise SevenElevenAuthError("no cached 7-ELEVEN refresh token")
    _CACHE["refresh_token"] = refresh_token
    try:
        payload = _post_token(
            REFRESH_PATH,
            {"RefreshToken": refresh_token},
            http,
            timeout,
            "token refresh",
        )
        access_token = _store_token_response(
            payload, "token refresh", keep_refresh=True
        )
        _CACHE["member_key"] = _member_source_key()
        return access_token
    except SevenElevenAuthError:
        _CACHE["access_token"] = None
        _CACHE["refresh_token"] = None
        _CACHE["expires_at"] = 0.0
        disk_cache.delete_entry(_TOKEN_DISK_KEY, _TOKEN_DISK_NAMESPACE)
        raise


def get_access_token(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    force_refresh: bool = False,
) -> str:
    """Return a valid LoveFood AccessToken, exchanging if needed.

    With ``force_refresh=True`` a new exchange is performed instead of
    using the cache (used after a refresh attempt has failed).

    Thread-safe: concurrent callers on a cold cache are serialized
    through ``_TOKEN_LOCK`` and re-check the in-process/disk cache
    once inside the lock, so only one broker/exchange request fires.
    """
    with _TOKEN_LOCK:
        return _get_access_token_unlocked(
            http, timeout=timeout, force_refresh=force_refresh
        )


def _get_access_token_unlocked(
    http: requests.Session | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    force_refresh: bool = False,
) -> str:
    source_key = _member_source_key()
    if source_key is None:
        # Raises with a message describing the missing configuration,
        # unless a member token can be resolved another way.
        _resolve_member_token()
        raise SevenElevenAuthError("7-ELEVEN live API is not configured")

    if not force_refresh:
        env_access = get_env_access_token()
        if env_access:
            if _token_expiry_epoch(env_access) <= time.time():
                raise SevenElevenAuthError(
                    "7-ELEVEN access token from DUSKDEAL_711_ACCESS_TOKEN is expired"
                )
            return env_access

    # Token broker: only when no local credential source is configured
    # (explicit local credentials always win over the bundled broker).
    broker_url = get_token_broker_url()
    if broker_url and _local_source_key() is None:
        if (
            not force_refresh
            and _CACHE["access_token"]
            and _CACHE["member_key"] == ("broker", broker_url)
            and time.time() < _CACHE["expires_at"]
        ):
            return _CACHE["access_token"]
        if not force_refresh:
            disk_token = _load_access_token(("broker", broker_url))
            if disk_token:
                return disk_token
        return _fetch_broker_token(http, timeout, broker_url)

    if (
        not force_refresh
        and _CACHE["access_token"]
        and _CACHE["member_key"] == source_key
        and time.time() < _CACHE["expires_at"]
    ):
        return _CACHE["access_token"]

    if not force_refresh:
        disk_token = _load_access_token(source_key)
        if disk_token:
            return disk_token

    if not force_refresh and _available_refresh_token():
        try:
            return refresh_access_token(http, timeout=timeout)
        except SevenElevenAuthError:
            if source_key[0] == "refresh":
                raise
            # Fall through to a fresh exchange via the member token.

    return exchange_member_token(http, timeout=timeout)


def decrypt_member_token(member_token: str, mall_key: str | None = None) -> dict:
    """Decrypt a captured ``mid_v`` with the mall key; return its payload.

    Used by ``duskdeal setup import`` to recover the caller's own
    MID/GID from a token their app generated. Raises
    :class:`SevenElevenAuthError` on failure; payload values are never
    logged by this module.
    """
    if not _crypto_available():
        raise SevenElevenAuthError(
            "the 'cryptography' package is required to import a member token; "
            "install the 'seven-eleven' extra ('duskdeal-cli[seven-eleven]')"
        )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = mall_key or get_mall_key()
    if not key:
        raise SevenElevenAuthError("no mall key available (env, mall.env or bundled)")
    value = normalize_member_token(member_token)
    try:
        ciphertext = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise SevenElevenAuthError("member token is not valid base64url") from exc
    key_bytes = key.encode("utf-8")
    aes_key = key_bytes[:32].ljust(32, b"\x00")
    iv = key_bytes[:12].ljust(12, b"\x00")
    try:
        plaintext = AESGCM(aes_key).decrypt(iv, ciphertext, None)
    except Exception as exc:
        raise SevenElevenAuthError(
            "member token decryption failed (wrong mall key or token format)"
        ) from exc
    try:
        payload = json.loads(plaintext)
    except ValueError as exc:
        raise SevenElevenAuthError("decrypted member token is not JSON") from exc
    if not isinstance(payload, dict) or not payload.get("MID") or not payload.get("GID"):
        raise SevenElevenAuthError("decrypted member token has no MID/GID fields")
    return payload


def member_ids_from_access_token(access_token: str) -> tuple[str, str]:
    """Extract (MID, GID) from an AccessToken JWT's member claims."""
    parts = access_token.strip().split(".")
    if len(parts) != 3:
        raise SevenElevenAuthError("access token is not a JWT")
    try:
        claims = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        )
    except Exception as exc:
        raise SevenElevenAuthError("access token JWT payload cannot be decoded") from exc
    mid = claims.get("member_identifier")
    gid = claims.get("group_member_identifier")
    if not isinstance(mid, str) or not mid or not isinstance(gid, str) or not gid:
        raise SevenElevenAuthError("access token JWT has no member identifier claims")
    return mid, gid


def extract_mid_v_from_har(har_path: str) -> str:
    """Return the first ``mid_v`` value found in a Reqable/mitm HAR file."""
    with open(har_path, encoding="utf-8") as f:
        entries = json.load(f).get("log", {}).get("entries", [])
    for entry in entries:
        url = (entry.get("request") or {}).get("url") or ""
        if "mid_v=" in url:
            return normalize_member_token(url)
    raise SevenElevenAuthError(f"no mid_v found in HAR file: {har_path}")


def extract_access_token_from_har(har_path: str) -> str:
    """Return the last LoveFood AccessToken issued in a HAR file."""
    with open(har_path, encoding="utf-8") as f:
        entries = json.load(f).get("log", {}).get("entries", [])
    access_token = None
    for entry in entries:
        url = (entry.get("request") or {}).get("url") or ""
        if "LoveFood/api/v1/auth/exchange" not in url:
            continue
        if (entry.get("response") or {}).get("status") != 200:
            continue
        try:
            element = json.loads(entry["response"]["content"]["text"]).get("element") or {}
            if element.get("AccessToken"):
                access_token = element["AccessToken"]
        except Exception:
            continue
    if not access_token:
        raise SevenElevenAuthError(f"no LoveFood AccessToken found in HAR file: {har_path}")
    return access_token


WEB_LOGIN_BASE = "https://www.openpoint.com.tw/auth/service"

CAPTCHA_ERROR_CODES = {"B111002", "B111003", "B151002"}


class WebLoginError(SevenElevenAuthError):
    """Web-login step failure carrying the server ``codeId``."""

    def __init__(self, code_id, description):
        super().__init__(f"{code_id}: {description}")
        self.code_id = str(code_id)
        self.description = description


def _web_login_post(session, path: str, data: dict, timeout: float = 20) -> dict:
    response = session.post(f"{WEB_LOGIN_BASE}{path}", data=data, timeout=timeout)
    try:
        payload = response.json()
    except Exception as exc:
        raise SevenElevenAuthError(
            f"7-ELEVEN web login {path} returned a non-JSON response (HTTP {response.status_code})"
        ) from exc
    if not isinstance(payload, dict):
        raise SevenElevenAuthError(f"7-ELEVEN web login {path} returned unexpected data")
    code_id = payload.get("codeId")
    if code_id not in (None, "200", 200, "0000", 0):
        raise WebLoginError(code_id, payload.get("codeDescription") or "login failed")
    return payload


def web_login_captcha(session, timeout: float = 20) -> bytes:
    """Fetch a login captcha image (JPEG bytes) for the current session."""
    payload = _web_login_post(session, "/getCaptcha", {}, timeout=timeout)
    img_info = payload.get("imgInfo")
    if not img_info:
        raise SevenElevenAuthError("7-ELEVEN web login captcha image missing in response")
    return base64.b64decode(img_info)


def web_login_validate(
    session, mobile_country: str, mobile: str, password: str, captcha_text: str,
    verify_type: str = "sms", timeout: float = 20,
) -> dict:
    """Step 1 of web login: validate credentials+captcha; triggers OTP send."""
    return _web_login_post(
        session,
        "/ajax/login/validate",
        {
            "mobileCountry": mobile_country,
            "mobile": mobile,
            "passwd": base64.b64encode(password.encode("utf-8")).decode("ascii"),
            "verify": captcha_text,
            "verifyType": verify_type,
        },
        timeout=timeout,
    )


def web_login_sms_resend(
    session, mobile_country: str, mobile: str, timeout: float = 20
) -> dict:
    """(Re)send the SMS OTP for web login."""
    return _web_login_post(
        session,
        "/ajax/login/member/resend-sms-code",
        {"mobile": mobile, "mobileCountry": mobile_country},
        timeout=timeout,
    )


def web_login_do_login(
    session, mobile_country: str, mobile: str, password: str,
    captcha_text: str, sms_code: str, timeout: float = 20,
) -> dict:
    """Step 2 of web login: submit credentials + SMS OTP; sets session cookies."""
    return _web_login_post(
        session,
        "/ajax/login/doLogin",
        {
            "mobileCountry": mobile_country,
            "mobile": mobile,
            "passwd": base64.b64encode(password.encode("utf-8")).decode("ascii"),
            "verify": captcha_text,
            "smsCode": sms_code,
        },
        timeout=timeout,
    )


def _find_member_ids_in_obj(obj, found: dict) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str) and value:
                low = key.lower()
                if not found.get("mid") and low in (
                    "member_identifier",
                    "memberid",
                    "member_id",
                ):
                    found["mid"] = value
                elif not found.get("gid") and low in (
                    "group_member_identifier",
                    "membergid",
                    "member_gid",
                    "gid",
                ):
                    found["gid"] = value
            _find_member_ids_in_obj(value, found)
    elif isinstance(obj, list):
        for item in obj:
            _find_member_ids_in_obj(item, found)


def extract_member_ids_from_session(
    session, payloads=(), timeout: float = 20, debug_sink=None
) -> tuple[str, str]:
    """Extract (MID, GID) after web login, from responses or the account page.

    Tries, in order: login response payloads, then the account pages
    (``/account/info``, ``/account``) with several field patterns.
    ``debug_sink(filename, text)``, if given, is called for each fetched
    account page so failures can be diagnosed from the saved HTML.
    """
    import re

    found: dict[str, str] = {}
    for payload in payloads or ():
        _find_member_ids_in_obj(payload, found)
        if found.get("mid") and found.get("gid"):
            break

    if not (found.get("mid") and found.get("gid")):
        # The post-login `token` cookie may be a JWT carrying the same
        # member claims as LoveFood access tokens.
        cookies = getattr(session, "cookies", None) or []
        cookie_items = (
            cookies.items()
            if isinstance(cookies, dict)
            else [(c.name, c.value) for c in cookies]
        )
        for _name, value in cookie_items:
            if not isinstance(value, str) or value.count(".") != 2:
                continue
            try:
                claims = json.loads(
                    base64.urlsafe_b64decode(
                        value.split(".")[1] + "=" * (-len(value.split(".")[1]) % 4)
                    )
                )
            except Exception:
                continue
            _find_member_ids_in_obj(claims, found)
            if found.get("mid") and found.get("gid"):
                break

    tried_urls: list[str] = []
    if not (found.get("mid") and found.get("gid")):
        for path in ("/account/info", "/account"):
            url = f"{WEB_LOGIN_BASE}{path}"
            try:
                response = session.get(url, timeout=timeout, allow_redirects=False)
                text = getattr(response, "text", "") or ""
                status = getattr(response, "status_code", "?")
                location = ""
                try:
                    location = response.headers.get("Location", "") or ""
                except Exception:
                    pass
                tried_urls.append(f"{url} -> {status} {location}".strip())
            except Exception as exc:
                tried_urls.append(f"{url} -> EXCEPTION {type(exc).__name__}")
                if debug_sink is not None:
                    debug_sink(
                        f"account-debug-{len(tried_urls)}.html",
                        f"request exception: {type(exc).__name__}: {exc}",
                    )
                continue
            if debug_sink is not None:
                debug_sink(f"account-debug-{len(tried_urls)}.html", text)

            # Hidden form inputs (the account-info form carries a gid
            # field); parse them structurally instead of regexing raw HTML.
            try:
                from html.parser import HTMLParser

                class _InputCollector(HTMLParser):
                    def __init__(self):
                        super().__init__()
                        self.inputs: dict[str, str] = {}

                    def handle_starttag(self, tag, attrs):
                        if tag == "input":
                            attr = dict(attrs)
                            if attr.get("name") and attr.get("value"):
                                self.inputs[attr["name"]] = attr["value"]

                collector = _InputCollector()
                collector.feed(text)
                for input_name, input_value in collector.inputs.items():
                    lowered = input_name.lower()
                    if not found.get("gid") and lowered in ("gid", "group_member_identifier"):
                        cleaned = re.sub(r"[\s-]", "", input_value)
                        if re.fullmatch(r"GID\d{14}", cleaned):
                            found["gid"] = cleaned
                        elif re.fullmatch(r"\d{14}", cleaned):
                            found["gid"] = "GID" + cleaned
                        elif len(cleaned) >= 14:
                            found["gid"] = cleaned
                    if not found.get("mid") and lowered in (
                        "mid",
                        "memberid",
                        "member_id",
                        "member_identifier",
                    ):
                        if len(input_value) >= 16:
                            found["mid"] = input_value
            except Exception:
                pass

            if not found.get("gid"):
                m = re.search(r"GID\d{14}", text) or re.search(
                    r"(?:group_member_identifier|memberGID|會員卡號|會員編號)[^0-9A-Za-z]{0,20}"
                    r"(\d{14})",
                    text,
                )
                if m:
                    found["gid"] = m.group(0) if m.group(0).startswith("GID") else "GID" + m.group(1)
            if not found.get("mid"):
                m = (
                    re.search(
                        r"""member_identifier["']?\s*[:=]\s*["']([A-Za-z0-9_-]{16,64})["']""",
                        text,
                    )
                    or re.search(
                        r"""member[_-]?id["']?\s*[:=]\s*["']([A-Za-z0-9_-]{16,64})["']""",
                        text,
                        re.I,
                    )
                    or re.search(
                        r""""MID"\s*:\s*"([A-Za-z0-9_-]{16,64})\"""", text
                    )
                )
                if m:
                    found["mid"] = m.group(1)
            if found.get("mid") and found.get("gid"):
                break

    mid, gid = found.get("mid"), found.get("gid")
    if gid and len(gid) == 14 and gid.isdigit():
        gid = "GID" + gid
    if not mid or not gid:
        if gid and not mid:
            raise SevenElevenAuthError(
                "logged in and GID was found, but MID is not exposed on the "
                "web account pages; import MID without packet capture via "
                "`setup import --from-device` or `--prefs` (rooted device), "
                "or `setup import --har`"
            )
        raise SevenElevenAuthError(
            "logged in, but MID/GID could not be located in login responses "
            f"or account pages (tried: {', '.join(tried_urls)}); "
            "fall back to `setup import --har` or `--prefs`, or share the "
            "saved account-debug-*.html structure (field labels only) "
            "from ~/.local/state/duskdeal/"
        )
    return mid, gid


def credential_status() -> dict:
    """Per-source configuration status for ``duskdeal setup show`` (lengths only)."""
    status: dict[str, dict] = {}
    for label in ("mall_key", "mid", "gid"):
        value, source = _setting_with_source(*_CREDENTIAL_ENV_VARS[label])
        if not value and label == "mall_key" and _DEFAULT_MALL_KEY:
            value, source = _DEFAULT_MALL_KEY, "bundled"
        status[label] = {
            "configured": bool(value),
            "source": source,
            "length": len(value) if value else 0,
        }
    for label, getter, env_vars in (
        ("member_token", get_env_member_token, _MEMBER_TOKEN_ENV_VARS),
        ("refresh_token", get_env_refresh_token, _REFRESH_TOKEN_ENV_VARS),
        ("access_token", get_env_access_token, _ACCESS_TOKEN_ENV_VARS),
    ):
        value = getter()
        _, source = _setting_with_source(*env_vars)
        status[label] = {
            "configured": bool(value),
            "source": source if value else "none",
            "length": len(value) if value else 0,
        }
    broker_url = get_token_broker_url()
    _, broker_source = _setting_with_source(*_TOKEN_BROKER_ENV_VARS)
    if broker_url and broker_source == "none":
        broker_source = "bundled"
    status["token_broker"] = {
        "configured": bool(broker_url),
        "source": broker_source if broker_url else "none",
        "length": len(broker_url) if broker_url else 0,
    }
    local_sp_key = get_local_sp_key()
    _, local_sp_source = _setting_with_source(*_LOCAL_SP_KEY_ENV_VARS)
    if local_sp_key and local_sp_source == "none":
        local_sp_source = "bundled"
    status["local_sp_key"] = {
        "configured": bool(local_sp_key),
        "source": local_sp_source if local_sp_key else "none",
        "length": len(local_sp_key) if local_sp_key else 0,
    }
    status["live_ready"] = has_live_credentials()
    return status
