"""Choose where to buy fuel, and how much, so the trip costs as little as possible.

Two planners, same inputs and outputs:

1. Free stops (stop_cost = 0): a greedy rule, applied at every station in route order:

       Is there cheaper fuel within one tank's reach?
         yes -> buy only enough to get there (often nothing)
         no  -> this is the cheapest fuel we can reach: fill the tank

   The destination counts as a "station" selling fuel at $0, so near the end we only
   buy what we need to arrive. For a fixed route this rule is optimal (Khuller,
   Malekian & Mestre, "To fill or not to fill", 2007). "First cheaper station ahead"
   comes from one backwards pass with a monotonic stack: O(n).

2. Stops cost something (stop_cost > 0, the realistic case): every stop takes a truck
   and a paid driver off the road for ~15-20 minutes. Minimising fuel cost alone makes
   the greedy rule top the tank off with 0.1 gallon at every slightly pricier station
   it passes. With a cost per stop the greedy rule is no longer optimal, so we use
   dynamic programming over (station, fuel level in whole miles): for each station
   and each possible fuel level, keep the cheapest way to get there. One pass over
   the stations, O(n * L) with L ~ 500 fuel levels, vectorized with numpy.

A fuel reserve (never let the tank drop below X miles, like real drivers do) works the
same in both: a tank of T miles with a reserve of R behaves exactly like a tank of
T - R miles that may run down to zero. So we plan on that smaller "usable" tank.

Pure Python + numpy, no Django: units are miles (of road, or of fuel in the tank)
until the very end, where they are converted to gallons and dollars.
"""

import math
from dataclasses import dataclass
from typing import Any, Protocol, Sequence

import numpy as np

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
    total_cost: float            # money spent on fuel on the road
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
    stop_cost: float = 0.0,
) -> FuelPlan:
    """`stations` may be in any order; those outside [0, route_miles] are ignored.
    `start_fuel_miles` defaults to a full tank. The tank never drops below
    `reserve_miles`, and the vehicle arrives with at least that much left.
    `stop_cost` is the dollar value of making one stop (time, driver pay); the plan
    minimises fuel cost + stop_cost * number of stops."""
    start_fuel = tank_range_miles if start_fuel_miles is None else min(max(start_fuel_miles, 0.0), tank_range_miles)
    if not 0 <= reserve_miles < tank_range_miles:
        raise ValueError("reserve_miles must be between 0 and the tank range")
    if stop_cost < 0:
        raise ValueError("stop_cost cannot be negative")
    if start_fuel < reserve_miles - EPS:
        raise NoFeasiblePlan("The starting fuel is below the required reserve.")

    stops_on_route = sorted(
        (s for s in stations if -EPS <= s.mile <= route_miles + EPS), key=lambda s: s.mile
    )
    usable_tank = tank_range_miles - reserve_miles
    usable_start = start_fuel - reserve_miles

    # The greedy plan is exact and also tells us whether the trip is possible at all
    # (it raises NoFeasiblePlan with a clear message if a gap is longer than a tank).
    greedy = _greedy_plan(stops_on_route, route_miles, usable_tank, usable_start, mpg, reserve_miles)
    stops = greedy
    if stop_cost > 0 and greedy:
        dp = _dp_plan(stops_on_route, route_miles, usable_tank, usable_start, mpg, reserve_miles, stop_cost)
        # The DP works in whole miles; keep whichever plan is cheaper overall (they are
        # equal up to rounding when stops are free, the DP wins as soon as they aren't).
        if dp is not None and _objective(dp, stop_cost) <= _objective(greedy, stop_cost) + EPS:
            stops = dp

    return FuelPlan(
        stops=stops,
        total_cost=sum(s.cost for s in stops),
        gallons_purchased=sum(s.gallons for s in stops),
        total_gallons_used=route_miles / mpg,
        start_fuel_gallons=start_fuel / mpg,
        route_miles=route_miles,
    )


def _objective(stops: list[FuelStop], stop_cost: float) -> float:
    return sum(s.cost for s in stops) + stop_cost * len(stops)


# ---------- planner 1: greedy (free stops) ----------

def _greedy_plan(stations, route_miles, tank, fuel, mpg, reserve_miles) -> list[FuelStop]:
    miles = [s.mile for s in stations] + [route_miles]  # destination is the last "station"
    prices = [s.price for s in stations] + [0.0]        # ...and its fuel is free
    next_cheaper = _next_cheaper(prices)

    plan: list[FuelStop] = []
    position = 0.0
    for i, station in enumerate(stations):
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
    return plan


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


# ---------- planner 2: dynamic programming (stops cost something) ----------

def _dp_plan(stations, route_miles, tank, start, mpg, reserve_miles, stop_cost) -> list[FuelStop] | None:
    """Cheapest plan for fuel cost + stop_cost * stops, with fuel in whole miles.

    best[f] = cheapest cost so far for being at the current station with f miles of
    usable fuel. At a station, buying from level f to level g > f costs
    (g - f) * unit_price + stop_cost. For every g at once:

        min over f < g of best[f] + (g - f) * c + stop_cost
          = g * c + stop_cost + min over f < g of (best[f] - f * c)

    and "min over f < g" for all g is one running minimum (np.minimum.accumulate).
    Positions are rounded to whole miles once (not per leg), so rounding never adds up.
    Returns None if the whole-mile version finds no plan (caller keeps the greedy one).
    """
    cap = int(math.floor(tank + EPS))
    levels = np.arange(cap + 1)
    best = np.full(cap + 1, np.inf)
    best[min(int(math.floor(start + EPS)), cap)] = 0.0

    positions = [int(round(s.mile)) for s in stations]
    came_from: list[np.ndarray] = []  # per station: level before buying, for each level after
    previous = 0
    for station, pos in zip(stations, positions):
        best = _drive_levels(best, pos - previous)
        previous = pos

        c = station.price / mpg  # dollars per mile of fuel
        shifted = best - levels * c
        running_min = np.minimum.accumulate(shifted)
        # index of that running minimum: last position where a new minimum was set
        running_arg = np.maximum.accumulate(np.where(shifted == running_min, levels, -1))
        # strictly below g: shift by one level
        min_below = np.concatenate(([np.inf], running_min[:-1]))
        arg_below = np.concatenate(([-1], running_arg[:-1]))

        buy_cost = min_below + levels * c + stop_cost
        buy = buy_cost < best - EPS
        came_from.append(np.where(buy, arg_below, levels))
        best = np.where(buy, buy_cost, best)

    final_leg = int(round(route_miles)) - previous
    if final_leg > cap or not np.isfinite(best[final_leg:]).any():
        return None
    level = final_leg + int(np.argmin(best[final_leg:]))

    # Walk back through the stations to recover where and how much we bought.
    plan: list[FuelStop] = []
    for i in range(len(stations) - 1, -1, -1):
        before = int(came_from[i][level])
        if before != level:
            s = stations[i]
            gallons = (level - before) / mpg
            plan.append(FuelStop(
                station=s, mile=s.mile, price=s.price, gallons=gallons, cost=gallons * s.price,
                fuel_on_arrival_gallons=(before + reserve_miles) / mpg,
            ))
        leg = positions[i] - (positions[i - 1] if i else 0)
        level = before + leg
    plan.reverse()
    return plan


def _drive_levels(best: np.ndarray, distance: int) -> np.ndarray:
    """Fuel levels after driving `distance` miles: level f + distance becomes f."""
    if distance <= 0:
        return best
    arrived = np.full_like(best, np.inf)
    if distance < len(best):
        arrived[: len(best) - distance] = best[distance:]
    return arrived
