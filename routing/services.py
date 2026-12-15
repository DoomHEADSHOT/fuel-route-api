"""The whole trip in one function: route -> stations along it -> cheapest stops -> response.

Only the routing API call is slow (~0.5-1 s), so its result is cached by start/finish.
Everything else (station search ~3 ms, optimization <1 ms) is recomputed per request,
which keeps answers correct when parameters (start_fuel) or station data change.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
from django.conf import settings
from django.core.cache import cache

from routing.corridor import cumulative_miles, get_station_index, resample
from routing.locations import Location
from routing.optimizer import FuelPlan, plan_fuel_stops
from routing.ors import Route, get_routing_client
from stations.geocoding import geocode_city

logger = logging.getLogger(__name__)

TANK_RANGE_MILES = 500.0
MPG = 10.0
ROUTE_CACHE_SECONDS = 60 * 60 * 24  # roads don't change often
MAP_POINT_SPACING_MILES = 1.0        # enough detail to draw a country-scale map


@dataclass
class RouteLookup:
    route: Route
    from_cache: bool


def warm_up() -> None:
    """Build the in-memory indexes when the server starts, not on the first request
    (city lookup from ~42k ZIP codes ~0.9 s, station KD-tree ~50 ms)."""
    started = time.perf_counter()
    try:
        geocode_city("Dallas", "TX")
        stations = len(get_station_index().stations)
    except Exception:  # e.g. database not migrated yet: requests will build it lazily
        logger.warning("Warm-up skipped; indexes will be built on the first request", exc_info=True)
        return
    logger.info("Warm-up done: %d stations in memory (%.0f ms)", stations, (time.perf_counter() - started) * 1000)


def get_route(start: Location, finish: Location) -> RouteLookup:
    """One routing API call per distinct trip; repeats are served from the cache."""
    raw = f"{settings.ORS_PROFILE}|{start.lat:.5f},{start.lng:.5f}|{finish.lat:.5f},{finish.lng:.5f}"
    key = "route:" + hashlib.sha256(raw.encode()).hexdigest()[:32]

    cached = cache.get(key)
    if cached is not None:
        return RouteLookup(Route(np.asarray(cached["points"]), cached["distance"], cached["duration"]), True)

    route = get_routing_client().route(start, finish)
    cache.set(key, {
        "points": route.points.tolist(),
        "distance": route.distance_miles,
        "duration": route.duration_seconds,
    }, ROUTE_CACHE_SECONDS)
    return RouteLookup(route, False)


def plan_trip(start: Location, finish: Location, start_fuel: float = 1.0, reserve_fuel: float = 0.1,
              stop_cost: float = 0.0) -> dict:
    started = time.perf_counter()
    lookup = get_route(start, finish)
    route = lookup.route

    stations = get_station_index().along_route(route.points, route.distance_miles)
    plan = plan_fuel_stops(
        stations, route.distance_miles,
        tank_range_miles=TANK_RANGE_MILES, mpg=MPG,
        start_fuel_miles=start_fuel * TANK_RANGE_MILES,
        reserve_miles=reserve_fuel * TANK_RANGE_MILES,
        stop_cost=stop_cost,
    )

    response = build_response(start, finish, route, plan, reserve_fuel, average_route_price(stations))
    response["planning"] = {
        "objective": "minimise fuel cost + stop_cost for each stop",
        "stop_cost": stop_cost,
        "reserve_gallons": response["vehicle"]["reserve_gallons"],
    }
    response["meta"] = {
        "routing_api_calls": 0 if lookup.from_cache else 1,
        "route_from_cache": lookup.from_cache,
        "stations_along_route": len(stations),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }
    return response


def average_route_price(stations) -> float | None:
    """Plain average price of the stations along the route (used only when nothing is bought)."""
    return sum(s.price for s in stations) / len(stations) if stations else None


# ---------- response shaping ----------

def money(value: float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def build_response(start: Location, finish: Location, route: Route, plan: FuelPlan,
                   reserve_fuel: float, route_price: float | None) -> dict:
    stops = []
    for n, stop in enumerate(plan.stops, 1):
        s = stop.station
        stops.append({
            "stop": n,
            "mile": round(stop.mile, 1),
            "station": {
                "opis_id": s.opis_id,
                "name": s.name,
                "address": s.address,
                "city": s.city,
                "state": s.state,
                "lat": round(s.lat, 6),
                "lng": round(s.lng, 6),
                "position_precision": s.geo_precision,
                "off_route_miles": round(s.off_route_miles, 1),
            },
            "price_per_gallon": round(stop.price, 3),
            "gallons": round(stop.gallons, 2),
            "cost": money(stop.cost),
            "fuel_on_arrival_gallons": round(stop.fuel_on_arrival_gallons, 2),
        })

    # Total = sum of the rounded stop costs, so the numbers add up exactly for the reader.
    total_cost = sum((s["cost"] for s in stops), Decimal("0.00"))

    # Fuel bought on the road has an exact, known price. Only the fuel that was already in
    # the tank at departure has an unknown price (bought before the trip), so only those
    # gallons are estimated: at the average price paid on this trip, or, if nothing was
    # bought, at the average price of stations along the route.
    from_start_tank = max(plan.total_gallons_used - plan.gallons_purchased, 0.0)
    if plan.gallons_purchased > 0:
        tank_price = float(total_cost) / plan.gallons_purchased
        price_basis = "the average price paid at this trip's stops"
    else:
        tank_price = route_price
        price_basis = "the average price of stations along the route (no stop was needed)"
    tank_value = money(from_start_tank * tank_price) if tank_price else None

    return {
        "start": _place(start),
        "finish": _place(finish),
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
        },
        "vehicle": {
            "range_miles": TANK_RANGE_MILES,
            "miles_per_gallon": MPG,
            "start_fuel_gallons": round(plan.start_fuel_gallons, 2),
            "reserve_gallons": round(reserve_fuel * TANK_RANGE_MILES / MPG, 2),
        },
        "summary": {
            "total_fuel_cost": total_cost,
            "gallons_purchased": round(plan.gallons_purchased, 2),
            "number_of_stops": len(stops),
            "total_gallons_used": round(plan.total_gallons_used, 2),
            "gallons_from_starting_tank": round(from_start_tank, 2),
            "starting_tank_price_estimate": round(tank_price, 3) if tank_price else None,
            "starting_tank_fuel_value": tank_value,
            "trip_fuel_cost_estimate": (total_cost + tank_value) if tank_value is not None else None,
            "explanation": (
                "total_fuel_cost is the exact money spent at the fuel stops (known prices). "
                "trip_fuel_cost_estimate adds the fuel burned from the tank the truck started with: "
                f"its purchase price is unknown, so it is valued at {price_basis}."
            ),
        },
        "fuel_stops": stops,
        "map": _geojson(start, finish, route, stops),
    }


def _place(loc: Location) -> dict:
    return {"label": loc.label, "lat": round(loc.lat, 6), "lng": round(loc.lng, 6)}


def _geojson(start: Location, finish: Location, route: Route, stops: list[dict]) -> dict:
    """GeoJSON for any map library. Coordinates are [lng, lat], as GeoJSON requires.
    The line is resampled to ~1 point per mile: same picture, a fraction of the bytes."""
    miles = cumulative_miles(route.points)
    if miles[-1] > MAP_POINT_SPACING_MILES:
        line, _ = resample(route.points, miles, MAP_POINT_SPACING_MILES)
    else:
        line = route.points
    coordinates = np.round(line[:, ::-1], 5).tolist()

    def point(lat, lng, **properties):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, lat]},
                "properties": properties}

    features = [
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coordinates},
         "properties": {"kind": "route"}},
        point(start.lat, start.lng, kind="start", label=start.label),
        point(finish.lat, finish.lng, kind="finish", label=finish.label),
    ]
    for s in stops:
        features.append(point(
            s["station"]["lat"], s["station"]["lng"], kind="fuel_stop", stop=s["stop"],
            name=s["station"]["name"], price_per_gallon=s["price_per_gallon"],
            gallons=s["gallons"], cost=str(s["cost"]), mile=s["mile"],
            fuel_on_arrival_gallons=s["fuel_on_arrival_gallons"],
        ))
    return {"type": "FeatureCollection", "features": features}
