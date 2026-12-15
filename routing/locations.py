"""Turn what the user typed ('Chicago, IL' or '41.88,-87.63') into a point on the map.

Done offline with the bundled ZIP data, so the routing API is the only network call
our endpoint ever makes."""

import re
from dataclasses import dataclass

from stations.geocoding import US_STATES, geocode_city

# Rough box around the lower 48 states. The task says "within the USA", and a truck
# can't drive to Hawaii; Alaska is reachable only through Canada.
LAT_RANGE = (24.3, 49.5)
LNG_RANGE = (-125.0, -66.8)

COORDINATES = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
# "<city><separator><2-letter state>", separator = comma, period, semicolon or spaces.
CITY_STATE = re.compile(r"^\s*(.+?)[\s,.;]+([A-Za-z]{2})\.?\s*$")


class LocationError(ValueError):
    """The user's input can't be turned into a US location. The message is user-facing."""


@dataclass(frozen=True)
class Location:
    label: str
    lat: float
    lng: float


def parse_location(text: str) -> Location:
    text = (text or "").strip()
    if not text:
        raise LocationError("Location is required, e.g. 'Chicago, IL' or '41.8781,-87.6298'.")

    if m := COORDINATES.match(text):
        lat, lng = float(m.group(1)), float(m.group(2))
        _check_in_usa(lat, lng, text)
        return Location(label=f"{lat:.5f},{lng:.5f}", lat=lat, lng=lng)

    # Be forgiving with what people type: "Dallas, TX", "Dallas TX", "dallas,tx",
    # "Washington, D.C.", "Washington. DC " all mean the same place.
    cleaned = re.sub(r"\bD\.\s*C\.?", "DC", text, flags=re.IGNORECASE)
    m = CITY_STATE.match(cleaned)
    city, state = (m.group(1).strip(" ,.;"), m.group(2).upper()) if m else ("", "")
    if not city or state not in US_STATES:
        raise LocationError(
            f"Could not understand '{text}'. Use 'City, ST' (e.g. 'Dallas, TX') or 'lat,lng'."
        )

    coords = geocode_city(city, state)
    if coords is None:
        raise LocationError(f"Unknown US city: '{city}, {state}'.")
    lat, lng = coords
    _check_in_usa(lat, lng, text)
    return Location(label=f"{city.title()}, {state}", lat=lat, lng=lng)


def _check_in_usa(lat: float, lng: float, text: str) -> None:
    if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LNG_RANGE[0] <= lng <= LNG_RANGE[1]):
        raise LocationError(f"'{text}' is outside the contiguous United States.")
