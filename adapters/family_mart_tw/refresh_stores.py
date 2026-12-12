"""Detached refresher for the FamilyMart store directory cache.

Spawned (detached, output discarded) by
:func:`adapters.family_mart_tw.catalog._spawn_background_refresh`
when the on-disk directory is stale but within its grace window: the
CLI invocation that noticed the staleness serves the stale copy
immediately, and this process updates the cache for the next run.

Single-flight: acquires the ``family-stores-refresh.lock`` file next
to the cache entries (stale locks older than the catalog's lock TTL
are taken over), refreshes with ``_force_refresh=True`` so it never
takes the serve-stale path itself, then releases the lock.  All
failures are swallowed — a failed background refresh simply leaves
the stale entry in place for the next attempt.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from adapters.family_mart_tw.catalog import (
    _STORES_REFRESH_LOCK_TTL,
    _fetch_all_stores,
    _refresh_lock_path,
)


def _acquire_lock(path: Path | None = None) -> bool:
    lock = path or _refresh_lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _attempt in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                return False
            if age <= _STORES_REFRESH_LOCK_TTL:
                return False
            try:
                lock.unlink()
            except OSError:
                return False
            continue
        except OSError:
            return False
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return True
    return False


def main() -> int:
    lock = _refresh_lock_path()
    if not _acquire_lock(lock):
        return 0
    try:
        _fetch_all_stores(_force_refresh=True)
    except Exception:  # fail-soft: stale entry stays for the next run
        pass
    finally:
        try:
            lock.unlink(missing_ok=True)  # type: ignore[call-arg]
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
