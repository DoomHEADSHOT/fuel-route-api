"""Find the fuel stations along a route, and at which mile each one appears.

Stations are loaded from the database once per process into numpy arrays plus a
KD-tree, so a request never queries the database. Per request we:
  1. measure the route (cumulative miles at every point),
  2. resample it every half mile so long straight segments have no gaps,
  3. ask a KD-tree built on those route points: "for each station, which route
     point is closest, and how far is it?" (one vectorized call for all stations),
  4. keep the stations close enough to the road; their mile marker is the
     cumulative distance of their closest route point.
"""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.spatial import cKDTree

from stations.geo import EARTH_RADIUS_MI, chord_for, haversine, surface_for, to_xyz
from stations.models import FuelStation

RESAMPLE_STEP_MILES = 0.5

# How far from the road a station may be, depending on how well we know its position.
# Exact/exit positions sit on the highway; a city-center position can be miles off.
MAX_OFFSET_MILES = {
    FuelStation.GeoPrecision.STATION: 2.0,
    FuelStation.GeoPrecision.EXIT: 2.0,
    FuelStation.GeoPrecision.CITY: 8.0,
}


@dataclass(frozen=True)
class RouteStation:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float
    lat: float
    lng: float
    geo_precision: str
    mile: float             # distance from the start, along the road
    off_route_miles: float  # straight-line distance from the road


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    """Distance from the start at every point: [0, d1, d1+d2, ...]."""
    seg = haversine(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1], EARTH_RADIUS_MI)
    return np.concatenate(([0.0], np.cumsum(seg)))


def resample(points: np.ndarray, miles: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Points every `step` miles along the route (linear interpolation between vertices)."""
    targets = np.arange(0.0, miles[-1], step)
    targets = np.append(targets, miles[-1])
    lat = np.interp(targets, miles, points[:, 0])
    lng = np.interp(targets, miles, points[:, 1])
    return np.column_stack((lat, lng)), targets


class StationIndex:
    def __init__(self, stations: list[dict]):
        self.stations = stations
        self.lat = np.array([s["latitude"] for s in stations], dtype=float)
        self.lng = np.array([s["longitude"] for s in stations], dtype=float)
        self.max_offset = np.array(
            [MAX_OFFSET_MILES.get(s["geo_precision"], 0.0) for s in stations], dtype=float
        )
        self.xyz = to_xyz(self.lat, self.lng) if stations else np.empty((0, 3))
        self.tree = cKDTree(self.xyz) if stations else None

    @classmethod
    def from_database(cls) -> "StationIndex":
        rows = (
            FuelStation.objects.exclude(latitude__isnull=True)
            .exclude(geo_precision=FuelStation.GeoPrecision.NONE)
            .values("opis_id", "name", "address", "city", "state", "price",
                    "latitude", "longitude", "geo_precision")
        )
        return cls([{**r, "price": float(r["price"])} for r in rows])

    def along_route(self, points: np.ndarray, distance_miles: float | None = None) -> list[RouteStation]:
        if self.tree is None or len(points) < 2:
            return []

        miles = cumulative_miles(points)
        if distance_miles and miles[-1] > 0:
            miles *= distance_miles / miles[-1]  # trust the routing API's road distance
        dense, dense_miles = resample(points, miles, RESAMPLE_STEP_MILES)

        # Step 1 (cheap pre-filter): only stations within the widest corridor of ANY route point.
        route_tree = cKDTree(to_xyz(dense[:, 0], dense[:, 1]))
        widest = chord_for(max(MAX_OFFSET_MILES.values()), EARTH_RADIUS_MI)
        nearby = sorted({i for hits in self.tree.query_ball_point(route_tree.data, widest) for i in hits})
        if not nearby:
            return []

        # Step 2: exact distance to the road and mile marker for those candidates.
        nearby = np.array(nearby)
        chord, nearest = route_tree.query(self.xyz[nearby])
        offset = surface_for(chord, EARTH_RADIUS_MI)
        keep = offset <= self.max_offset[nearby]

        result = []
        for i, off, j in zip(nearby[keep], offset[keep], nearest[keep]):
            s = self.stations[i]
            result.append(RouteStation(
                opis_id=s["opis_id"], name=s["name"], address=s["address"], city=s["city"],
                state=s["state"], price=s["price"], lat=s["latitude"], lng=s["longitude"],
                geo_precision=s["geo_precision"], mile=float(dense_miles[j]),
                off_route_miles=float(off),
            ))
        result.sort(key=lambda r: r.mile)
        return result


@lru_cache(maxsize=1)
def get_station_index() -> StationIndex:
    """Built on first use, then kept in memory for the life of the process.
    (After reloading stations, restart the server to pick up the new data.)"""
    return StationIndex.from_database()
