"""Payload slimming for token-sensitive output.

Pure stdlib recursive stripping: ``picture_url`` values (long URLs) are
pure token cost for AI consumers, and coordinates are redundant once a
store has been located.  Semantics:

- ``compact`` strips coordinates and, unless ``pictures``, pictures.
- ``coordinates`` keeps coordinates under ``compact`` (pictures still
  stripped unless ``pictures``); ``coordinates`` + ``pictures`` under
  ``compact`` is full output.
- ``no_pictures`` strips pictures only, and wins over ``pictures``.

When nothing is stripped the payload is returned unchanged; when
stripping, a new structure is built so the input is never mutated.
"""

from __future__ import annotations


def slim_payload(
    payload: dict,
    *,
    compact: bool = False,
    no_pictures: bool = False,
    pictures: bool = False,
    coordinates: bool = False,
) -> dict:
    strip_coordinates = compact and not coordinates
    strip_pictures = no_pictures or (compact and not pictures)
    if not strip_coordinates and not strip_pictures:
        return payload

    remove: set[str] = set()
    if strip_pictures:
        remove.add("picture_url")
    if strip_coordinates:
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
