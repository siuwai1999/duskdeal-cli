"""On-disk cache shared by all adapters and CLI helpers.

The CLI is a fresh process on every invocation, so the in-process
caches adapters keep for repeated calls within one run cannot survive
across runs.  This module persists the slow-changing, expensive-to-
fetch payloads (store directories, price indexes, store info,
geocoding results, access tokens) under ``~/.cache/duskdeal/`` so a
warm run skips those network round trips entirely.

Design rules:

- Every operation fails soft: a corrupt/unreadable entry is a cache
  miss, a failed write returns ``False`` — caching must never break a
  query.
- Writes are atomic (temp file + ``os.replace``) so concurrent CLI
  processes cannot observe a half-written entry.
- ``private=True`` entries (access tokens) are written with mode
  ``0o600``.
- Freshness is judged by the entry's wall-clock ``fetched_at``
  timestamp plus a caller-supplied TTL; stale entries remain readable
  via :func:`read_entry` so callers can fall back to them when a
  refresh fails.
- Filenames are ``<namespace>-<short-hash>.json``: the hash keys the
  entry (addresses/keywords/store ids never appear in filenames).
- Disabled by ``DUSKDEAL_NO_CACHE`` (truthy) or :func:`force_disabled`
  (the CLI ``--no-cache`` flag); the directory can be overridden with
  ``DUSKDEAL_CACHE_DIR``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

CACHE_DIR_ENV = "DUSKDEAL_CACHE_DIR"
NO_CACHE_ENV = "DUSKDEAL_NO_CACHE"

_TRUTHY = {"1", "true", "yes", "on"}
_NAMESPACE_RE = re.compile(r"[^a-z0-9-]+")

# Tri-state runtime override: None = follow the environment.
_override: bool | None = None
_override_lock = threading.Lock()


def cache_dir() -> Path:
    """Root cache directory (``$DUSKDEAL_CACHE_DIR`` or ``~/.cache/duskdeal``)."""
    override = os.environ.get(CACHE_DIR_ENV)
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "duskdeal"


def set_enabled(value: bool | None) -> None:
    """Set/clear the runtime override (``None`` follows the environment)."""
    global _override
    with _override_lock:
        _override = value


def enabled() -> bool:
    """True when the disk cache may be read and written."""
    if _override is not None:
        return _override
    return os.environ.get(NO_CACHE_ENV, "").strip().lower() not in _TRUTHY


@contextmanager
def force_disabled() -> Iterator[None]:
    """Temporarily disable the cache, restoring the prior state on exit."""
    global _override
    with _override_lock:
        previous = _override
        _override = False
    try:
        yield
    finally:
        with _override_lock:
            _override = previous


def _path_for(key: str, namespace: str) -> Path:
    clean_ns = _NAMESPACE_RE.sub("-", namespace.lower()).strip("-") or "entry"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return cache_dir() / f"{clean_ns}-{digest}.json"


def _read_file(path: Path) -> tuple[Any, float] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fetched_at = float(data["fetched_at"])
        return data["payload"], fetched_at
    except Exception:
        return None


def read_entry(key: str, namespace: str) -> tuple[Any, float] | None:
    """Return ``(payload, fetched_at_epoch)`` regardless of age, or None."""
    if not enabled():
        return None
    return _read_file(_path_for(key, namespace))


def read_fresh(key: str, namespace: str, ttl: float) -> Any | None:
    """Return the payload only when its age is under ``ttl`` seconds."""
    entry = read_entry(key, namespace)
    if entry is None:
        return None
    payload, fetched_at = entry
    if time.time() - fetched_at >= ttl:
        return None
    return payload


def write_entry(
    key: str, namespace: str, payload: Any, *, private: bool = False
) -> bool:
    """Persist ``payload`` (JSON-serializable) atomically; fail-soft."""
    if not enabled():
        return False
    path = _path_for(key, namespace)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        envelope = {"version": 1, "fetched_at": time.time(), "payload": payload}
        tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600 if private else 0o644)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)  # type: ignore[call-arg]
        except Exception:
            pass
        return False


def delete_entry(key: str, namespace: str) -> None:
    """Remove one entry (fail-soft)."""
    try:
        _path_for(key, namespace).unlink(missing_ok=True)  # type: ignore[call-arg]
    except Exception:
        pass


def cache_status() -> dict:
    """Doctor-facing summary: directory, enabled flag, entry metadata.

    Only filenames' namespace prefixes are reported (never payloads or
    keys), so this is safe to print for a token entry too.
    """
    entries = []
    directory = cache_dir()
    try:
        paths = sorted(directory.glob("*.json"))
    except Exception:
        paths = []
    now = time.time()
    for path in paths:
        try:
            stat = path.stat()
            fetched = _read_file(path)
            age = round(now - fetched[1]) if fetched else None
            namespace = path.name.rsplit("-", 1)[0]
            entries.append({
                "name": namespace,
                "age_seconds": age,
                "size_bytes": stat.st_size,
            })
        except Exception:
            continue
    return {"dir": str(directory), "enabled": enabled(), "entries": entries}
