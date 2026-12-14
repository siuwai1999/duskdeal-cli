"""Generic transport to the private data-proxy worker.

No brand/chain knowledge lives here: callers pass a fully-formed
worker URL and get back the worker's JSON (which forwards the
upstream payload unchanged).  Access to the worker is guarded by a
single shared key (env ``DUSKDEAL_PROXY_KEY`` when present — empty
sends no key header, the explicit opt-out — else the bundled
``DEFAULT_PROXY_KEY``, sent as ``X-Duskdeal-Proxy-Key``); the actual
credentials for each upstream never leave the worker and are never
present in these requests.

Failures (non-2xx status, non-JSON body, transport errors) raise
:class:`adapters.base.AdapterError`.  A 401 from the worker almost
always means the shared proxy key is wrong/missing, so the message
names the ``DUSKDEAL_PROXY_KEY`` env var explicitly instead of
letting callers render an empty result.
"""

from __future__ import annotations

import os

import requests

from adapters.base import AdapterError
from adapters.http_client import http_client

PROXY_KEY_ENV_VAR = "DUSKDEAL_PROXY_KEY"
PROXY_KEY_HEADER = "X-Duskdeal-Proxy-Key"
# Bundled shared proxy key: a public client key (it ships in every
# downloaded CLI).  Abuse control is the worker rate limiter; rotation
# requires a CLI release.  Env ``DUSKDEAL_PROXY_KEY`` when present wins
# (empty = send no key header, the explicit opt-out).
DEFAULT_PROXY_KEY = '07292b41ee64fc7fed37ab0b47bf0d52f3cbb3a9a0310f131e49a25d7158575a'


def proxy_headers() -> dict:
    """Headers for worker calls; includes the proxy key when configured.

    Env present (even empty → no header) wins; otherwise the bundled
    ``DEFAULT_PROXY_KEY`` is sent so proxy mode works out of the box.
    """
    if PROXY_KEY_ENV_VAR in os.environ:
        key = os.environ[PROXY_KEY_ENV_VAR].strip()
    else:
        key = (DEFAULT_PROXY_KEY or "").strip()
    if key:
        return {PROXY_KEY_HEADER: key}
    return {}


def _status_of(response) -> int | None:
    status = getattr(response, "status_code", None)
    if isinstance(status, bool) or not isinstance(status, int):
        return None
    return status


def _status_from_text(exc) -> int | None:
    text = str(exc).strip()
    head = text.split(None, 1)[0] if text else ""
    return int(head) if head.isdigit() and len(head) == 3 else None


def _adapter_error_for_status(status: int) -> AdapterError:
    if status == 401:
        return AdapterError(
            "proxy request failed: HTTP 401 (worker rejected the proxy key; "
            f"check the {PROXY_KEY_ENV_VAR} environment variable)"
        )
    return AdapterError(f"proxy request failed: HTTP {status}")


def _request_json(method: str, url, *, json_body=None, params=None, timeout=20, session=None):
    http = http_client(session)
    try:
        if method == "POST":
            post_kwargs = {}
            if params is not None:
                post_kwargs["params"] = params
            response = http.post(
                url,
                json=json_body,
                headers=proxy_headers(),
                timeout=timeout,
                **post_kwargs,
            )
        else:
            response = http.get(
                url,
                headers=proxy_headers(),
                timeout=timeout,
            )
    except requests.RequestException as exc:
        status = _status_of(getattr(exc, "response", None)) or _status_from_text(exc)
        if status is not None and status >= 400:
            raise _adapter_error_for_status(status) from exc
        raise AdapterError(f"proxy request failed: {exc}") from exc

    status = _status_of(response)
    if status is not None and status >= 400:
        raise _adapter_error_for_status(status)

    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        status = (
            _status_of(getattr(exc, "response", None))
            or status
            or _status_from_text(exc)
        )
        if status is not None and status >= 400:
            raise _adapter_error_for_status(status) from exc
        raise AdapterError(f"proxy request failed: {exc}") from exc

    try:
        return response.json()
    except ValueError as exc:
        raise AdapterError(f"proxy request failed: non-JSON response: {exc}") from exc


def proxy_get_json(url, timeout=20, session=None) -> dict:
    """GET ``url`` through the worker; return the decoded JSON body."""
    return _request_json("GET", url, timeout=timeout, session=session)


def proxy_post_json(url, body, params=None, timeout=20, session=None) -> dict:
    """POST ``body`` (as JSON) to ``url`` through the worker."""
    return _request_json(
        "POST", url, json_body=body, params=params, timeout=timeout, session=session
    )
