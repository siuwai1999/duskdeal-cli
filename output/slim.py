"""Output finalization: payload slimming + value normalization.

Pure stdlib recursive processing: ``picture_url`` values (long URLs) are
pure token cost for AI consumers, and coordinates are redundant once a
store has been located.  Semantics:

- ``compact`` strips coordinates and, unless ``pictures``, pictures.
- ``coordinates`` keeps coordinates under ``compact`` (pictures still
  stripped unless ``pictures``); ``coordinates`` + ``pictures`` under
  ``compact`` is full output.
- ``no_pictures`` strips pictures only, and wins over ``pictures``.

Normalization always applies (even when nothing is stripped), so the
same store renders identically across commands/chains: ``address``
strings are NFKC-normalized (full-width -> half-width, whitespace
collapsed) and ``latitude``/``longitude``/``lat``/``lng`` numbers are
rounded to 5 decimal places, at any nesting level.  Nothing else
changes (names, for example, are untouched).  A new structure is
built so the input is never mutated.
"""

from __future__ import annotations

import re
import unicodedata

_COORD_KEYS = {"latitude", "longitude", "lat", "lng"}
_WHITESPACE = re.compile(r"\s+")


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

    remove: set[str] = set()
    if strip_pictures:
        remove.add("picture_url")
    if strip_coordinates:
        remove.update({"latitude", "longitude"})

    def _process(value):
        if isinstance(value, dict):
            processed = {}
            for key, item in value.items():
                if key in remove:
                    continue
                if key == "address" and isinstance(item, str):
                    processed[key] = _WHITESPACE.sub(
                        " ", unicodedata.normalize("NFKC", item)
                    ).strip()
                elif (
                    key in _COORD_KEYS
                    and isinstance(item, (int, float))
                    and not isinstance(item, bool)
                ):
                    processed[key] = round(float(item), 5)
                else:
                    processed[key] = _process(item)
            return processed
        if isinstance(value, list):
            return [_process(item) for item in value]
        if isinstance(value, tuple):
            return tuple(_process(item) for item in value)
        return value

    return _process(payload)
