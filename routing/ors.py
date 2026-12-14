"""Client for the OpenRouteService directions API: exactly one HTTP call per route."""

import re
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import requests
from django.conf import settings

from routing.locations import Location

METERS_PER_MILE = 1609.344


class RoutingError(Exception):
    """The routing service failed or could not find a route. The message is user-facing."""

    def __init__(self, message: str, upstream_status: int | None = None):
        super().__init__(message)
        self.upstream_status = upstream_status


@dataclass(frozen=True)
class Route:
    points: np.ndarray        # shape (N, 2): one [lat, lng] row per point along the road
    distance_miles: float
    duration_seconds: float


class RoutingClient:
    def __init__(self, api_key: str, base_url: str, profile: str, timeout: float,
                 session: requests.Session | None = None):
        if not api_key:
            raise RoutingError("ORS_API_KEY is not set. Add it to your .env file.")
        self.url = f"{base_url.rstrip('/')}/v2/directions/{profile}/geojson"
        self.timeout = timeout
        # One Session for the whole process: the TCP/TLS connection is reused between
        # requests, which saves ~100-300 ms per call.
        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": api_key,
            "Accept": "application/geo+json, application/json",
        })

    def route(self, start: Location, finish: Location) -> Route:
        body = {
            # ORS wants [longitude, latitude], the opposite order of what people write.
            "coordinates": [[start.lng, start.lat], [finish.lng, finish.lat]],
            "instructions": False,     # no turn-by-turn text: smaller, faster answer
            "radiuses": [5000, 5000],  # a city center may be up to 5 km from a road
        }
        try:
            response = self.session.post(self.url, json=body, timeout=self.timeout)
        except requests.RequestException as exc:
            raise RoutingError(f"Routing service unreachable: {exc.__class__.__name__}") from exc

        if response.status_code != 200:
            raise RoutingError(self._error_message(response), upstream_status=response.status_code)

        try:
            feature = response.json()["features"][0]
            coordinates = feature["geometry"]["coordinates"]
            summary = feature["properties"].get("summary", {})
        except (ValueError, KeyError, IndexError) as exc:
            raise RoutingError("Routing service returned an unexpected answer.") from exc

        points = np.asarray(coordinates, dtype=float)[:, [1, 0]]  # [lng, lat] -> [lat, lng]
        return Route(
            points=points,
            distance_miles=summary.get("distance", 0.0) / METERS_PER_MILE,
            duration_seconds=summary.get("duration", 0.0),
        )

    @staticmethod
    def _error_message(response: requests.Response) -> str:
        try:
            detail = response.json()["error"]
            detail = detail.get("message", detail) if isinstance(detail, dict) else detail
        except (ValueError, KeyError, TypeError):
            # Not JSON (e.g. an HTML error page): keep the page title or the first words.
            title = re.search(r"<title>(.*?)</title>", response.text, re.S | re.I)
            detail = title.group(1).strip() if title else " ".join(re.sub(r"<[^>]+>", " ", response.text).split())[:150]
        if response.status_code in (401, 403):
            return f"Routing service rejected the API key ({response.status_code})."
        if response.status_code == 410:
            return f"Routing service address is outdated ({detail}). Check ORS_BASE_URL."
        if response.status_code == 429:
            return "Routing service rate limit reached, try again in a minute."
        return f"Routing service error ({response.status_code}): {detail}"


@lru_cache(maxsize=1)
def get_routing_client() -> RoutingClient:
    """One shared client per process, built from settings."""
    return RoutingClient(
        api_key=settings.ORS_API_KEY,
        base_url=settings.ORS_BASE_URL,
        profile=settings.ORS_PROFILE,
        timeout=settings.ORS_TIMEOUT_SECONDS,
    )
