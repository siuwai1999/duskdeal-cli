"""JSON output: the primary, AI-friendly output format.

Every command emits a single JSON object on stdout, including a
``schema_version`` so consumers can pin to a shape. Errors go to
stderr as JSON too, with a non-zero exit code.
"""

from __future__ import annotations

import json as _json
import sys

SCHEMA_VERSION = 1


def emit(payload: dict) -> None:
    """Write a successful result as JSON to stdout."""
    _json.dump({"schema_version": SCHEMA_VERSION, **payload}, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


def emit_error(code: str, message: str) -> None:
    """Write an error as JSON to stderr."""
    _json.dump(
        {"schema_version": SCHEMA_VERSION, "error": {"code": code, "message": message}},
        sys.stderr,
        ensure_ascii=False,
    )
    sys.stderr.write("\n")
