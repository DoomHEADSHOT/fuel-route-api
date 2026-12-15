from unittest import mock

import numpy as np

import requests
from django.test import SimpleTestCase

from routing.locations import Location, LocationError, parse_location
from routing.ors import RoutingClient, RoutingError

CHICAGO = Location("Chicago, IL", 41.85, -87.68)
DALLAS = Location("Dallas, TX", 32.78, -96.80)


class ParseLocationTests(SimpleTestCase):
    def test_city_and_state(self):
        loc = parse_location("chicago, il")
        self.assertEqual(loc.label, "Chicago, IL")
        self.assertAlmostEqual(loc.lat, 41.85, delta=0.2)

    def test_coordinates(self):
        loc = parse_location(" 41.8781 , -87.6298 ")
        self.assertEqual((loc.lat, loc.lng), (41.8781, -87.6298))

    def test_forgiving_formats(self):
        for text in ["Dallas, TX", "Dallas TX", "dallas,tx", " Dallas ,  tx "]:
            with self.subTest(text=text):
                self.assertEqual(parse_location(text).label, "Dallas, TX")
        for text in ["Washington, DC", "Washington. DC ", "Washington, D.C.", "washington dc"]:
            with self.subTest(text=text):
                self.assertEqual(parse_location(text).label, "Washington, DC")
        self.assertEqual(parse_location("New York NY").label, "New York, NY")
        self.assertEqual(parse_location("St. Louis, MO").label, "St. Louis, MO")

    def test_rejects_bad_input(self):
        for text in ["", "Chicago", "Chicago, XX", "Atlantis, TX", "48.85,2.35", "Honolulu, HI"]:
            with self.subTest(text=text), self.assertRaises(LocationError):
                parse_location(text)


def fake_response(status=200, payload=None, text=""):
    response = mock.Mock(status_code=status, text=text)
    response.json.return_value = payload
    if payload is None:
        response.json.side_effect = ValueError("no json")
    return response


ORS_OK = {
    "type": "FeatureCollection",
    "features": [{
        "geometry": {"type": "LineString", "coordinates": [[-87.68, 41.85], [-92.0, 37.0], [-96.80, 32.78]]},
        "properties": {"summary": {"distance": 1_545_000.0, "duration": 52_000.0}},
    }],
}


class RoutingClientTests(SimpleTestCase):
    def make_client(self, response=None, error=None):
        session = mock.Mock(headers={})
        session.post.return_value = response
        if error:
            session.post.side_effect = error
        client = RoutingClient("test-key", "https://ors.example", "driving-hgv", 5, session=session)
        return client, session

    def test_successful_route(self):
        client, session = self.make_client(fake_response(payload=ORS_OK))
        route = client.route(CHICAGO, DALLAS)

        self.assertEqual(session.post.call_count, 1)  # exactly one API call
        url = session.post.call_args.args[0]
        body = session.post.call_args.kwargs["json"]
        self.assertEqual(url, "https://ors.example/v2/directions/driving-hgv/geojson")
        self.assertEqual(body["coordinates"], [[-87.68, 41.85], [-96.80, 32.78]])  # lng, lat
        self.assertEqual(route.points[0].tolist(), [41.85, -87.68])                # lat, lng
        self.assertAlmostEqual(route.distance_miles, 960.0, delta=0.1)

    def test_bad_api_key(self):
        client, _ = self.make_client(fake_response(403, {"error": "Access to this API has been disallowed"}))
        with self.assertRaisesMessage(RoutingError, "rejected the API key"):
            client.route(CHICAGO, DALLAS)

    def test_no_route_found(self):
        payload = {"error": {"code": 2009, "message": "Route could not be found"}}
        client, _ = self.make_client(fake_response(404, payload))
        with self.assertRaisesMessage(RoutingError, "Route could not be found"):
            client.route(CHICAGO, DALLAS)

    def test_html_error_page_is_summarised(self):
        page = "<html><head><title>Deprecated HeiGIT API URL</title></head><body>...</body></html>"
        client, _ = self.make_client(fake_response(410, text=page))
        with self.assertRaisesMessage(RoutingError, "outdated (Deprecated HeiGIT API URL)"):
            client.route(CHICAGO, DALLAS)

    def test_network_failure(self):
        client, _ = self.make_client(error=requests.ConnectTimeout())
        with self.assertRaisesMessage(RoutingError, "unreachable"):
            client.route(CHICAGO, DALLAS)

    def test_missing_api_key(self):
        with self.assertRaisesMessage(RoutingError, "ORS_API_KEY"):
            RoutingClient("", "https://ors.example", "driving-hgv", 5)


class CorridorTests(SimpleTestCase):
    """A made-up straight road going north along longitude -97, from lat 32 to 34
    (about 138 miles), with stations at known distances from it."""

    def setUp(self):
        from routing.corridor import StationIndex

        def station(opis_id, lat, lng, precision="station", price=3.0):
            return {"opis_id": opis_id, "name": f"S{opis_id}", "address": "", "city": "", "state": "TX",
                    "price": price, "latitude": lat, "longitude": lng, "geo_precision": precision}

        one_mile_east = 1 / 59.6  # degrees of longitude per mile at ~33°N
        self.index = StationIndex([
            station(1, 32.0, -97.0),                                  # at the start
            station(2, 33.0, -97.0 + one_mile_east),                  # 1 mile off, middle
            station(3, 33.5, -97.0 + 5 * one_mile_east),              # 5 miles off: too far for "station"
            station(4, 33.5, -97.0 + 5 * one_mile_east, "city"),      # 5 miles off but only city-level: kept
            station(5, 36.0, -97.0),                                  # far beyond the end
        ])
        # Only two vertices, ~138 miles apart: resampling must fill the gap.
        self.road = np.array([[32.0, -97.0], [34.0, -97.0]])

    def test_finds_stations_with_mile_markers(self):
        found = self.index.along_route(self.road)
        self.assertEqual([s.opis_id for s in found], [1, 2, 4])  # sorted by mile
        by_id = {s.opis_id: s for s in found}
        self.assertAlmostEqual(by_id[1].mile, 0.0, delta=0.5)
        self.assertAlmostEqual(by_id[2].mile, 69.1, delta=0.6)   # 1° of latitude ≈ 69.1 miles
        self.assertAlmostEqual(by_id[2].off_route_miles, 1.0, delta=0.1)

    def test_scales_to_the_road_distance_from_the_api(self):
        # Roads wiggle: if the API says 150 road miles, mile markers stretch to match.
        found = {s.opis_id: s for s in self.index.along_route(self.road, distance_miles=150)}
        self.assertAlmostEqual(found[2].mile, 75.0, delta=0.6)
