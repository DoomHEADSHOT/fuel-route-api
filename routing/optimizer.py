"""Choose where to buy fuel, and how much, so the trip costs as little as possible.

The rule, applied at every station in route order:

    Is there cheaper fuel within one tank's reach?
      yes -> buy only enough to get there (often nothing)
      no  -> this is the cheapest fuel we can reach: fill the tank

The destination counts as a "station" selling fuel at $0, so near the end we only
buy what we need to arrive. For a fixed route this greedy rule is optimal
(Khuller, Malekian & Mestre, "To fill or not to fill", 2007).

"First cheaper station ahead" is found for every station in one backwards pass
with a monotonic stack, so the whole plan is O(n).

A fuel reserve (never let the tank drop below X miles, like real drivers do) keeps
the rule optimal: a tank of T miles with a reserve of R behaves exactly like a tank
of T - R miles that may run down to zero. So we plan on that smaller "usable" tank.

Pure Python, no Django: units are miles (of road, or of fuel in the tank) until
the very end, where they are converted to gallons and dollars.
"""

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

EPS = 1e-9


class PricedStop(Protocol):
    mile: float   # position along the route
    price: float  # dollars per gallon


class NoFeasiblePlan(Exception):
    """The vehicle cannot complete the trip (a gap longer than one tank). User-facing."""


@dataclass(frozen=True)
class FuelStop:
    station: Any                 # the station object we were given (e.g. RouteStation)
    mile: float
    price: float
    gallons: float               # bought here
    cost: float                  # gallons * price
    fuel_on_arrival_gallons: float


@dataclass(frozen=True)
class FuelPlan:
    stops: list[FuelStop]
    total_cost: float            # money spent on the road
    gallons_purchased: float
    total_gallons_used: float    # whole trip, including the fuel we started with
    start_fuel_gallons: float
    route_miles: float


def plan_fuel_stops(
    stations: Sequence[PricedStop],
    route_miles: float,
    *,
    tank_range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_miles: float | None = None,
    reserve_miles: float = 0.0,
) -> FuelPlan:
    """`stations` may be in any order; those outside [0, route_miles] are ignored.
    `start_fuel_miles` defaults to a full tank. The tank never drops below
    `reserve_miles`, and the vehicle arrives with at least that much left."""
    start_fuel = tank_range_miles if start_fuel_miles is None else min(max(start_fuel_miles, 0.0), tank_range_miles)
    if not 0 <= reserve_miles < tank_range_miles:
        raise ValueError("reserve_miles must be between 0 and the tank range")
    if start_fuel < reserve_miles - EPS:
        raise NoFeasiblePlan("The starting fuel is below the required reserve.")

    # Plan on the usable part of the tank only (see module docstring).
    tank = tank_range_miles - reserve_miles
    fuel = start_fuel - reserve_miles

    stops_on_route = sorted(
        (s for s in stations if -EPS <= s.mile <= route_miles + EPS), key=lambda s: s.mile
    )
    miles = [s.mile for s in stops_on_route] + [route_miles]  # destination is the last "station"
    prices = [s.price for s in stops_on_route] + [0.0]        # ...and its fuel is free

    next_cheaper = _next_cheaper(prices)

    plan: list[FuelStop] = []
    position = 0.0
    for i, station in enumerate(stops_on_route):
        fuel -= _drive(position, miles[i], fuel)
        position = miles[i]

        j = next_cheaper[i]  # always exists: the destination costs $0
        distance_to_cheaper = miles[j] - miles[i]
        target = distance_to_cheaper if distance_to_cheaper <= tank + EPS else tank
        buy = target - fuel
        if buy > EPS:
            gallons = buy / mpg
            plan.append(FuelStop(
                station=station, mile=miles[i], price=prices[i], gallons=gallons,
                cost=gallons * prices[i], fuel_on_arrival_gallons=(fuel + reserve_miles) / mpg,
            ))
            fuel = target

    _drive(position, route_miles, fuel)  # last leg to the destination

    return FuelPlan(
        stops=plan,
        total_cost=sum(s.cost for s in plan),
        gallons_purchased=sum(s.gallons for s in plan),
        total_gallons_used=route_miles / mpg,
        start_fuel_gallons=start_fuel / mpg,
        route_miles=route_miles,
    )


def _next_cheaper(prices: list[float]) -> list[int | None]:
    """For each index, the index of the first later entry with a strictly lower price.

    Walk backwards keeping a stack of candidates whose prices increase from bottom to
    top; anything not cheaper than the current price can never be "first cheaper" for
    an earlier station, so it is popped. Each index is pushed and popped once: O(n)."""
    result: list[int | None] = [None] * len(prices)
    stack: list[int] = []
    for i in range(len(prices) - 1, -1, -1):
        while stack and prices[stack[-1]] >= prices[i]:
            stack.pop()
        result[i] = stack[-1] if stack else None
        stack.append(i)
    return result


def _drive(from_mile: float, to_mile: float, fuel: float) -> float:
    distance = to_mile - from_mile
    if distance > fuel + EPS:
        raise NoFeasiblePlan(
            f"No fuel station reachable between mile {from_mile:.0f} and mile {to_mile:.0f} "
            f"({distance:.0f} miles with {fuel:.0f} miles of fuel left)."
        )
    return distance
