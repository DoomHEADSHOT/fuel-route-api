"""Offline city -> coordinates lookup, built from the US ZIP code data bundled
with the `zipcodes` package. No network calls."""

import re
from collections import defaultdict
from functools import lru_cache

import zipcodes

# The 50 states + DC.
US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
}


def normalize_city(name: str) -> str:
    """'St. Louis' and 'Saint Louis' -> 'STLOUIS'; 'De Forest' and 'DeForest' -> 'DEFOREST'."""
    name = name.upper()
    name = re.sub(r"\bSAINT\b", "ST", name)
    name = re.sub(r"\bFORT\b", "FT", name)
    name = re.sub(r"\bMOUNT\b", "MT", name)
    return re.sub(r"[^A-Z0-9]", "", name)


@lru_cache(maxsize=1)
def _city_index() -> dict[tuple[str, str], tuple[float, float]]:
    """Map (normalized city, state) -> average lat/lng of all its ZIP codes."""
    points = defaultdict(list)
    for z in zipcodes.list_all():
        if not z["lat"] or not z["long"]:
            continue
        lat, lng = float(z["lat"]), float(z["long"])
        for city in [z["city"], *(z["acceptable_cities"] or [])]:
            points[(normalize_city(city), z["state"])].append((lat, lng))

    return {
        key: (
            sum(lat for lat, _ in pts) / len(pts),
            sum(lng for _, lng in pts) / len(pts),
        )
        for key, pts in points.items()
    }


def geocode_city(city: str, state: str) -> tuple[float, float] | None:
    return _city_index().get((normalize_city(city), state.upper()))
