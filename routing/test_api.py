from unittest import mock

import numpy as np
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from routing.corridor import get_station_index
from routing.ors import Route, RoutingError
from stations.models import FuelStation

# A made-up straight road: 2 points, lat 32 -> 41 along longitude -97 (~622 miles).
ROAD = Route(points=np.array([[32.0, -97.0], [41.0, -97.0]]), distance_miles=622.0, duration_seconds=36000)


def add_station(opis_id, lat, price, precision="station"):
    FuelStation.objects.create(
        opis_id=opis_id, name=f"Station {opis_id}", address="I-35", city="Town", state="KS",
        rack_id=1, price=price, latitude=lat, longitude=-97.0, geo_precision=precision,
    )


class TripPlanApiTests(TestCase):
    def setUp(self):
        cache.clear()
        get_station_index.cache_clear()  # rebuild the in-memory index from this test's stations
        add_station(1, 33.0, "3.500")   # ~ mile 69
        add_station(2, 36.0, "2.900")   # ~ mile 276
        add_station(3, 39.0, "3.100")   # ~ mile 484
        self.client = APIClient()
        self.routing = mock.patch("routing.services.get_routing_client").start()
        self.routing.return_value.route.return_value = ROAD
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(get_station_index.cache_clear)

    def get(self, **params):
        params = {"start": "Dallas, TX", "finish": "Omaha, NE", **params}
        return self.client.get("/api/route/", params)

    def test_plans_cheapest_stops(self):
        res = self.get(reserve_fuel=0)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        # Full tank (500 mi). Station 1 ($3.50) has cheaper fuel ahead: buy nothing.
        # Station 2 ($2.90, mile ~276): arrive with 224 mi of fuel; the destination is 346 mi
        # away and within reach, so buy only the missing 122 mi = 12.2 gal. Station 3: nothing.
        self.assertEqual([s["station"]["opis_id"] for s in body["fuel_stops"]], [2])
        stop = body["fuel_stops"][0]
        self.assertAlmostEqual(stop["gallons"], 12.2, delta=0.1)
        self.assertAlmostEqual(body["summary"]["total_fuel_cost"], stop["cost"])
        self.assertAlmostEqual(body["summary"]["total_gallons_used"], 62.2)
        self.assertEqual(body["map"]["type"], "FeatureCollection")
        self.assertIn("/map/?start=Dallas", body["map_url"])

    def test_default_reserve_and_cost_breakdown(self):
        body = self.get().json()  # default reserve: 10% = 50 miles = 5 gallons
        stop, summary = body["fuel_stops"][0], body["summary"]
        self.assertAlmostEqual(stop["gallons"], 17.2, delta=0.1)  # 5 gal more, to arrive with the reserve
        self.assertAlmostEqual(body["vehicle"]["reserve_gallons"], 5.0)
        # 62.2 gal burned: 17.2 bought on the road + 45 from the starting tank (50 - 5 reserve left).
        self.assertAlmostEqual(summary["gallons_from_starting_tank"], 45.0, delta=0.1)
        # Bought fuel keeps its exact cost; only the 45 starting-tank gallons are estimated,
        # at the average price paid on this trip ($2.90 here, the only stop).
        self.assertAlmostEqual(summary["starting_tank_price_estimate"], 2.9, places=3)
        self.assertAlmostEqual(summary["starting_tank_fuel_value"], 45.0 * 2.9, delta=0.05)
        self.assertAlmostEqual(
            summary["trip_fuel_cost_estimate"],
            summary["total_fuel_cost"] + summary["starting_tank_fuel_value"], places=2,
        )
        self.assertIn("average price paid at this trip's stops", summary["explanation"])

    def test_no_stop_trip_estimate_uses_route_average(self):
        summary = self.get(reserve_fuel=0, start_fuel=1).json()["summary"]
        self.assertGreater(summary["number_of_stops"], 0)  # sanity: this trip needs a stop
        short = Route(points=np.array([[32.0, -97.0], [37.0, -97.0]]), distance_miles=345.0, duration_seconds=1)
        self.routing.return_value.route.return_value = short
        body = self.get(start="Austin, TX", reserve_fuel=0).json()
        self.assertEqual(body["summary"]["number_of_stops"], 0)
        self.assertEqual(body["summary"]["total_fuel_cost"], 0)
        self.assertAlmostEqual(body["summary"]["starting_tank_price_estimate"], (3.5 + 2.9) / 2, places=3)
        self.assertIn("no stop was needed", body["summary"]["explanation"])

    def test_start_fuel_below_reserve_is_400(self):
        res = self.get(start_fuel=0.05, reserve_fuel=0.1)
        self.assertEqual(res.status_code, 400)
        self.assertIn("reserve", str(res.json()["start_fuel"]))

    def test_one_routing_call_then_cache(self):
        first = self.get().json()["meta"]
        second = self.get(start_fuel=0.5).json()["meta"]  # different fuel, same trip: route reused
        self.assertEqual((first["routing_api_calls"], second["routing_api_calls"]), (1, 0))
        self.assertTrue(second["route_from_cache"])
        self.assertEqual(self.routing.return_value.route.call_count, 1)

    def test_post_json_works_too(self):
        res = self.client.post("/api/route/", {"start": "Dallas, TX", "finish": "Omaha, NE"}, format="json")
        self.assertEqual(res.status_code, 200)

    def test_invalid_input_is_400(self):
        res = self.get(start="Atlantis, TX", start_fuel=2)
        self.assertEqual(res.status_code, 400)
        self.assertIn("start", res.json())
        self.assertIn("start_fuel", res.json())

    def test_impossible_trip_is_422(self):
        res = self.get(start_fuel=0.05, reserve_fuel=0)  # 25 miles of fuel, first station at mile ~69
        self.assertEqual(res.status_code, 422)
        self.assertIn("No fuel station reachable", res.json()["error"])

    def test_routing_failure_is_502(self):
        self.routing.return_value.route.side_effect = RoutingError("Routing service unreachable")
        res = self.get()
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json()["error"], "Routing service unreachable")

    def test_map_page_renders(self):
        res = self.client.get("/map/?start=Dallas,%20TX&finish=Omaha,%20NE")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "leaflet")

    def test_home_redirects_to_map(self):
        res = self.client.get("/")
        self.assertRedirects(res, "/map/")

    def test_api_index_lists_the_endpoint(self):
        res = self.client.get("/api/", HTTP_ACCEPT="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertIn("/api/route/?start=Chicago", res.json()["endpoints"]["plan_trip"]["example"])

    def test_browsable_api_shows_a_form_with_one_input_per_field(self):
        res = self.client.get("/api/route/?start=Dallas,%20TX&finish=Omaha,%20NE", HTTP_ACCEPT="text/html")
        self.assertEqual(res.status_code, 200)
        for field in ("start", "finish", "start_fuel", "reserve_fuel"):
            self.assertContains(res, f'name="{field}"')

    def test_null_numbers_mean_defaults(self):
        res = self.client.post("/api/route/", {
            "start": "Dallas, TX", "finish": "Omaha. NE ", "start_fuel": None, "reserve_fuel": None,
        }, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertAlmostEqual(res.json()["vehicle"]["start_fuel_gallons"], 50.0)
        self.assertAlmostEqual(res.json()["vehicle"]["reserve_gallons"], 5.0)

    def test_stop_cost_parameter(self):
        body = self.get(stop_cost=5).json()
        self.assertEqual(body["planning"]["stop_cost"], 5)
        self.assertEqual(self.get().json()["planning"]["stop_cost"], 0)  # default: cheapest fuel
        self.assertEqual(self.get(stop_cost=-1).status_code, 400)

    def test_warm_up_builds_the_indexes(self):
        from routing.services import warm_up
        get_station_index.cache_clear()
        warm_up()
        self.assertEqual(get_station_index.cache_info().currsize, 1)
        self.assertEqual(len(get_station_index().stations), 3)
