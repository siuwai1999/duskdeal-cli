"""Payload slimming for token-sensitive output (``--compact`` / ``--no-pictures``).

Pure stdlib recursive stripping: ``picture_url`` values (long URLs) are
pure token cost for AI consumers, and coordinates are redundant once a
store has been located.  When no flag is enabled the payload is returned
unchanged; when stripping, a new structure is built so the input is
never mutated.
"""

from __future__ import annotations


def slim_payload(
    payload: dict, *, compact: bool = False, no_pictures: bool = False
) -> dict:
    if not compact and not no_pictures:
        return payload

    remove = {"picture_url"}
    if compact:
        remove.update({"latitude", "longitude"})

    def _strip(value):
        if isinstance(value, dict):
            return {
                key: _strip(item)
                for key, item in value.items()
                if key not in remove
            }
        if isinstance(value, list):
            return [_strip(item) for item in value]
        if isinstance(value, tuple):
            return tuple(_strip(item) for item in value)
        return value

    return _strip(payload)
