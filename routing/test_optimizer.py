import random
from dataclasses import dataclass
from functools import lru_cache

from django.test import SimpleTestCase

from routing.optimizer import NoFeasiblePlan, _dp_plan, _greedy_plan, plan_fuel_stops


@dataclass(frozen=True)
class S:
    name: str
    mile: float
    price: float


class WorkedExampleTests(SimpleTestCase):
    """The example from the design discussion: 900-mile road, full 500-mile tank."""

    def setUp(self):
        self.stations = [S("A", 100, 3.50), S("B", 300, 2.90), S("C", 450, 3.80), S("D", 700, 3.00)]

    def test_buys_at_b_and_d_only(self):
        plan = plan_fuel_stops(self.stations, 900)
        self.assertEqual([(s.station.name, round(s.gallons, 6)) for s in plan.stops], [("B", 30), ("D", 10)])
        self.assertAlmostEqual(plan.total_cost, 117.0)
        self.assertAlmostEqual(plan.gallons_purchased, 40.0)
        self.assertAlmostEqual(plan.total_gallons_used, 90.0)

    def test_station_order_does_not_matter(self):
        plan = plan_fuel_stops(list(reversed(self.stations)), 900)
        self.assertAlmostEqual(plan.total_cost, 117.0)


class EdgeCaseTests(SimpleTestCase):
    def test_short_trip_needs_no_stop(self):
        plan = plan_fuel_stops([S("A", 100, 3.0)], 400)
        self.assertEqual(plan.stops, [])
        self.assertEqual(plan.total_cost, 0)
        self.assertAlmostEqual(plan.total_gallons_used, 40.0)

    def test_starting_almost_empty_buys_at_first_station(self):
        plan = plan_fuel_stops([S("A", 10, 3.0), S("B", 400, 4.0)], 600, start_fuel_miles=20)
        # A is the cheapest fuel within reach: fill the tank there (buy 490 miles = 49 gal).
        # Arrive at B with 500 - 390 = 110 miles; the destination is 200 away -> buy 90 miles.
        self.assertEqual([s.station.name for s in plan.stops], ["A", "B"])
        self.assertAlmostEqual(plan.stops[0].gallons, 49.0)
        self.assertAlmostEqual(plan.stops[1].gallons, 9.0)

    def test_never_buys_more_than_a_tank(self):
        # Cheap fuel at mile 0 but the trip is 900 miles: fill to 500 there, not 900.
        plan = plan_fuel_stops([S("A", 0, 2.0), S("B", 450, 9.0)], 900, start_fuel_miles=0)
        self.assertAlmostEqual(plan.stops[0].gallons, 50.0)
        self.assertTrue(all(s.fuel_on_arrival_gallons * 10 + s.gallons * 10 <= 500 + 1e-6 for s in plan.stops))

    def test_gap_longer_than_a_tank_is_impossible(self):
        with self.assertRaisesMessage(NoFeasiblePlan, "No fuel station reachable"):
            plan_fuel_stops([S("A", 100, 3.0), S("B", 700, 3.0)], 900)

    def test_cannot_reach_the_first_station(self):
        with self.assertRaises(NoFeasiblePlan):
            plan_fuel_stops([S("A", 100, 3.0)], 900, start_fuel_miles=50)

    def test_ignores_stations_outside_the_route(self):
        plan = plan_fuel_stops([S("before", -5, 1.0), S("A", 300, 3.0), S("after", 950, 1.0)], 700)
        self.assertEqual([s.station.name for s in plan.stops], ["A"])


def brute_force_cost(stations, route, tank, start_fuel, stop_cost=0.0):
    """Slow but obviously correct: try every whole-mile amount at every station.
    With whole-mile inputs an optimal plan buys whole miles, so this is exact.
    Returns fuel cost + stop_cost per station where something is bought."""
    stations = sorted(stations, key=lambda s: s.mile)
    miles = [s.mile for s in stations] + [route]

    @lru_cache(maxsize=None)
    def best(i, fuel):  # cheapest cost from station i, arriving with `fuel`
        if i == len(stations):
            return 0.0
        options = []
        for buy in range(0, tank - fuel + 1):
            left = fuel + buy - (miles[i + 1] - miles[i])
            if left >= 0:
                stop = stop_cost if buy > 0 else 0.0
                options.append(buy / 10 * stations[i].price + stop + best(i + 1, left))
        return min(options, default=float("inf"))

    first = miles[0]
    if first > start_fuel:
        return float("inf")
    return best(0, start_fuel - first)


class ReserveTests(SimpleTestCase):
    def test_reserve_equals_a_smaller_tank(self):
        stations = [S("A", 100, 3.5), S("B", 300, 2.9), S("C", 450, 3.8), S("D", 700, 3.0)]
        with_reserve = plan_fuel_stops(stations, 900, reserve_miles=50)
        smaller_tank = plan_fuel_stops(stations, 900, tank_range_miles=450, start_fuel_miles=450)
        self.assertAlmostEqual(with_reserve.total_cost, smaller_tank.total_cost)
        self.assertEqual([s.station.name for s in with_reserve.stops], [s.station.name for s in smaller_tank.stops])

    def test_never_drops_below_reserve(self):
        stations = [S("A", 100, 3.5), S("B", 300, 2.9), S("C", 450, 3.8), S("D", 700, 3.0)]
        plan = plan_fuel_stops(stations, 900, reserve_miles=50)
        self.assertTrue(all(s.fuel_on_arrival_gallons >= 5 - 1e-9 for s in plan.stops))
        # Arrives with the reserve still in the tank: bought = used - (start - reserve).
        self.assertAlmostEqual(plan.gallons_purchased, 90 - (50 - 5))

    def test_reserve_can_make_a_trip_impossible(self):
        # A 480-mile gap is fine with a full 500-mile tank, not with a 50-mile reserve.
        stations = [S("A", 10, 3.0), S("B", 490, 3.0)]
        plan_fuel_stops(stations, 600)
        with self.assertRaises(NoFeasiblePlan):
            plan_fuel_stops(stations, 600, reserve_miles=50)


class StopCostTests(SimpleTestCase):
    def test_no_tiny_top_ups_at_stations_next_to_each_other(self):
        # The real-world bug: after filling up, every slightly pricier station passed
        # gets a 0.1-gallon top-off because, with free stops, that is "optimal".
        stations = [S("cheap", 100, 2.80), S("next door", 105, 2.85), S("across", 106, 2.86),
                    S("later", 400, 2.90), S("near end", 700, 2.95)]
        free = plan_fuel_stops(stations, 900)
        self.assertTrue(any(s.gallons < 1 for s in free.stops))  # shows the problem
        paid = plan_fuel_stops(stations, 900, stop_cost=20)
        self.assertTrue(all(s.gallons >= 1 for s in paid.stops))
        self.assertLess(len(paid.stops), len(free.stops))

    def test_dp_equals_greedy_when_stops_are_free(self):
        rng = random.Random(7)
        for trial in range(300):
            route = rng.randint(50, 1500)
            stations = sorted((S(str(k), rng.randint(0, route), round(rng.uniform(2.5, 4.5), 3))
                               for k in range(rng.randint(1, 30))), key=lambda s: s.mile)
            start = rng.randint(0, 500)
            try:
                greedy = _greedy_plan(stations, route, 500, start, 10, 0)
            except NoFeasiblePlan:
                continue
            dp = _dp_plan(stations, route, 500, start, 10, 0, 0.0)
            with self.subTest(trial=trial):
                self.assertAlmostEqual(sum(s.cost for s in dp), sum(s.cost for s in greedy), places=6)

    def test_matches_brute_force_with_a_stop_cost(self):
        rng = random.Random(11)
        for trial in range(300):
            tank = rng.randint(5, 15)
            route = rng.randint(5, 45)
            stations = [S(str(k), rng.randint(0, route), round(rng.uniform(2.5, 4.5), 2))
                        for k in range(rng.randint(0, 7))]
            start = rng.randint(0, tank)
            stop_cost = rng.choice([0.05, 0.2, 1.0])
            expected = brute_force_cost(stations, route, tank, start, stop_cost)
            with self.subTest(trial=trial):
                if expected == float("inf"):
                    with self.assertRaises(NoFeasiblePlan):
                        plan_fuel_stops(stations, route, tank_range_miles=tank, start_fuel_miles=start,
                                        stop_cost=stop_cost)
                else:
                    plan = plan_fuel_stops(stations, route, tank_range_miles=tank, start_fuel_miles=start,
                                           stop_cost=stop_cost)
                    got = plan.total_cost + stop_cost * len(plan.stops)
                    self.assertAlmostEqual(got, expected, places=6)

    def test_reserve_and_stop_cost_together(self):
        stations = [S("A", 100, 3.5), S("B", 300, 2.9), S("C", 450, 3.8), S("D", 700, 3.0)]
        plan = plan_fuel_stops(stations, 900, reserve_miles=50, stop_cost=20)
        self.assertTrue(all(s.fuel_on_arrival_gallons >= 5 - 1e-9 for s in plan.stops))


class MatchesBruteForceTests(SimpleTestCase):
    def test_random_trips(self):
        rng = random.Random(42)
        for trial in range(400):
            tank = rng.randint(5, 15)
            route = rng.randint(5, 45)
            stations = [S(str(k), rng.randint(0, route), round(rng.uniform(2.5, 4.5), 2))
                        for k in range(rng.randint(0, 7))]
            start = rng.randint(0, tank)
            expected = brute_force_cost(stations, route, tank, start)
            with self.subTest(trial=trial):
                if expected == float("inf"):
                    with self.assertRaises(NoFeasiblePlan):
                        plan_fuel_stops(stations, route, tank_range_miles=tank, start_fuel_miles=start)
                else:
                    plan = plan_fuel_stops(stations, route, tank_range_miles=tank, start_fuel_miles=start)
                    self.assertAlmostEqual(plan.total_cost, expected, places=6)
