"""Address -> coordinates geocoding (direct, online; no API key).

Uses the OpenStreetMap Nominatim search API.  All commands that take
coordinates also accept ``--address`` and resolve it through here,
so users can paste a plain address such as
``高雄市鹽埕區大勇路106號`` instead of looking up lat/lng first.
Failures are explicit: :class:`AddressNotFoundError` when nothing
matches, :class:`GeocodeError` when the service call itself fails.
"""

from __future__ import annotations

import re
import time
from typing import Any

from adapters import cache as disk_cache
from adapters.http_client import http_client

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Geocoding results are effectively permanent (addresses rarely move)
# and Nominatim's usage policy asks clients to cache results anyway.
_GEOCODE_CACHE_TTL = 90 * 24 * 3600.0
_GEOCODE_CACHE_NAMESPACE = "geocode"
_HEADERS = {
    "User-Agent": "duskdeal-cli/0.1 (+https://github.com/siuwai1999/duskdeal-cli)",
    "Accept": "application/json",
}


class GeocodeError(RuntimeError):
    """The geocoding service call failed or returned bad data."""


class AddressNotFoundError(GeocodeError):
    """No coordinates could be found for the given address."""


class InvalidCoordinatesError(ValueError):
    """Explicit --lat/--lng are outside their valid ranges."""


def validate_lat_lng(latitude: float | None, longitude: float | None) -> None:
    """Raise InvalidCoordinatesError for out-of-range coordinates.

    Some upstreams answer garbage coordinates with a successful
    empty result; validating at the CLI boundary keeps "invalid
    input" distinguishable from "no stock there".
    """
    if latitude is not None and not (-90 <= latitude <= 90):
        raise InvalidCoordinatesError(f"invalid latitude: {latitude} (must be -90..90)")
    if longitude is not None and not (-180 <= longitude <= 180):
        raise InvalidCoordinatesError(
            f"invalid longitude: {longitude} (must be -180..180)"
        )


def _query_variants(address: str) -> list[str]:
    """Query spellings to try, in order.

    Nominatim returns nothing for a full ``...106號`` address, but
    matches the house-number-first form (``106號, 大勇路, 鹽埕區,
    高雄市``) and, as a last resort, the road-only form.
    """
    address = address.strip()
    variants = [address]

    match = re.match(r"^(.*?)(市|縣)(.*?)(區|鄉|鎮)(.*?)(\d+)\s*號", address)
    if match:
        city = match.group(1) + match.group(2)
        town = match.group(3) + match.group(4)
        road = match.group(5)
        house = match.group(6) + "號"
        if road:
            # Known-good spelling for house-number addresses; try it
            # first to save a round trip (and the inter-query delay).
            variants.insert(0, f"{house}, {road}, {town}, {city}")

    road_only = re.sub(r"\d+\s*號.*$", "", address).strip()
    if road_only and road_only not in variants:
        variants.append(road_only)
    return variants


def _geocode_once(query: str, http: Any, timeout: float) -> tuple[float, float] | None:
    """One Nominatim lookup; None when the query matches nothing."""
    response = http.get(
        NOMINATIM_URL,
        params={
            "q": query,
            "format": "jsonv2",
            "limit": 1,
            "accept-language": "zh-TW",
        },
        headers=_HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or not data:
        return None
    first = data[0]
    if not isinstance(first, dict):
        raise GeocodeError(f"geocoding returned unexpected data for query {query!r}")
    try:
        latitude = float(first["lat"])
        longitude = float(first["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise GeocodeError(
            f"geocoding returned unexpected data for query {query!r}"
        ) from exc
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise GeocodeError(
            f"geocoding returned out-of-range coordinates for query {query!r}"
        )
    return latitude, longitude


def geocode_address(
    address: str,
    *,
    timeout: float = 15,
    session: Any = None,
) -> tuple[float, float]:
    """Resolve a free-text address to ``(latitude, longitude)``.

    Tries the address as given, then house-number-first and
    road-only spellings (Nominatim misses many ``...106號`` forms).
    Raises :class:`AddressNotFoundError` if no spelling matches and
    :class:`GeocodeError` on network/HTTP/invalid-response failures.
    Consecutive live queries are spaced to respect Nominatim's
    1-request-per-second policy.
    """
    if not address or not address.strip():
        raise AddressNotFoundError("no coordinates found for address: ")
    cache_key = address.strip()
    cached = disk_cache.read_fresh(
        cache_key, _GEOCODE_CACHE_NAMESPACE, ttl=_GEOCODE_CACHE_TTL
    )
    if isinstance(cached, (list, tuple)) and len(cached) == 2:
        try:
            lat, lng = float(cached[0]), float(cached[1])
        except (TypeError, ValueError):
            lat = lng = None  # corrupt entry: fall through to a live query
        if lat is not None and -90 <= lat <= 90 and -180 <= lng <= 180:
            return lat, lng
    http = http_client(session)
    variants = _query_variants(address)
    for index, query in enumerate(variants):
        if index and session is None:
            time.sleep(1.1)
        try:
            coords = _geocode_once(query, http, timeout)
        except GeocodeError:
            raise
        except Exception as exc:
            raise GeocodeError(
                f"geocoding failed for address {address!r}: {exc}"
            ) from exc
        if coords is not None:
            disk_cache.write_entry(
                cache_key, _GEOCODE_CACHE_NAMESPACE, [coords[0], coords[1]]
            )
            return coords
    raise AddressNotFoundError(f"no coordinates found for address: {address}")


def resolve_coordinates(
    address: str | None,
    latitude: float | None,
    longitude: float | None,
    *,
    session: Any = None,
) -> tuple[float, float] | None:
    """Coordinates from an address (preferred) or explicit lat/lng.

    Returns ``None`` when neither a non-empty address nor a complete
    lat/lng pair is given, letting callers apply their own
    missing-coordinates handling.  Geocoding failures propagate as
    :class:`GeocodeError` subclasses.
    """
    if address is not None and str(address).strip():
        return geocode_address(str(address), session=session)
    validate_lat_lng(latitude, longitude)
    if latitude is None or longitude is None:
        return None
    return float(latitude), float(longitude)
