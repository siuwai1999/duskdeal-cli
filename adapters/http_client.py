"""Shared HTTP plumbing: one connection-pooled ``requests.Session``.

Calling the module-level ``requests.get``/``requests.post`` functions
creates a fresh ``Session`` per call, redoing the TLS handshake (DNS +
TCP + TLS) on every request to the same host — the *primary* cost for
the bursts of same-host calls this CLI makes (7-ELEVEN address fills,
freshfoods categories, token + business calls).

A single process-wide ``Session`` with a generously sized connection
pool reuses connections per host.  urllib3's pool is thread-safe, and
the CLI already issues concurrent requests through the session it
passes around, so sharing one is safe here.  Callers that pass an
explicit ``session=`` (tests with fakes, ``setup`` flows) keep using
exactly that object.
"""

from __future__ import annotations

import threading
from typing import Any

import requests
from requests.adapters import HTTPAdapter

_session: requests.Session | None = None
_lock = threading.Lock()


def shared_session() -> requests.Session:
    """The process-wide pooled session, created lazily exactly once."""
    global _session
    if _session is None:
        with _lock:
            if _session is None:
                session = requests.Session()
                adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
                session.mount("https://", adapter)
                session.mount("http://", adapter)
                _session = session
    return _session


def http_client(session: Any = None) -> Any:
    """The caller's session if given, else the shared pooled session."""
    return session if session is not None else shared_session()
