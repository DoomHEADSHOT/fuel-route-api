from django.test import SimpleTestCase

from stations.matching import (
    StateMatcher,
    name_score,
    name_tokens,
    normalize_exit_ref,
    parse_exit,
    store_number,
)

# Big Cabin, OK (city center) and a made-up but realistic neighbourhood of OSM data.
CITY = (36.534, -95.2246)
EXIT_283 = {"osm_id": "node/1", "lat": 36.5500, "lng": -95.2200, "tags": {"highway": "motorway_junction", "ref": "283"}}
EXIT_289 = {"osm_id": "node/2", "lat": 36.6100, "lng": -95.1600, "tags": {"highway": "motorway_junction", "ref": "289"}}
WOODSHED = {"osm_id": "node/10", "lat": 36.5505, "lng": -95.2210, "tags": {"amenity": "fuel", "name": "Woodshed of Big Cabin"}}
SHELL_AT_EXIT = {"osm_id": "node/11", "lat": 36.5495, "lng": -95.2190, "tags": {"amenity": "fuel", "name": "Shell"}}
LOVES_412 = {"osm_id": "way/12", "lat": 36.5200, "lng": -95.2400, "tags": {"amenity": "fuel", "brand": "Love's", "ref": "412"}}
LOVES_999 = {"osm_id": "way/13", "lat": 36.4800, "lng": -95.3000, "tags": {"amenity": "fuel", "brand": "Love's", "ref": "999"}}


class TextParsingTests(SimpleTestCase):
    def test_parse_exit(self):
        self.assertEqual(parse_exit("I-44, EXIT 283 & US-69"), "283")
        self.assertEqual(parse_exit("I-75, EXIT 144-B"), "144B")
        self.assertEqual(parse_exit("I-94, EXIT 15 B"), "15B")
        self.assertEqual(parse_exit("I-20 Exit 472"), "472")
        self.assertIsNone(parse_exit("US-59 & SR-224"))

    def test_normalize_exit_ref(self):
        self.assertEqual(normalize_exit_ref("283A;283B"), ["283A", "283B"])
        self.assertEqual(normalize_exit_ref("144 B"), ["144B"])

    def test_name_tokens_drop_generic_words_and_numbers(self):
        self.assertEqual(name_tokens("LOVES TRAVEL STOP #412"), {"LOVES"})
        self.assertEqual(name_tokens("Love's Travel Stop"), {"LOVES"})
        self.assertEqual(name_tokens("PILOT TRAVEL CENTERS #1243"), {"PILOT"})
        self.assertEqual(name_tokens("FLYING J TRAVEL PLAZA"), {"FLYINGJ"})

    def test_store_number(self):
        self.assertEqual(store_number("KWIK TRIP #796"), "796")
        self.assertIsNone(store_number("CONOCO"))


class NameScoreTests(SimpleTestCase):
    def test_brand_and_store_number_is_certain(self):
        self.assertEqual(name_score("LOVES TRAVEL STOP #412", LOVES_412["tags"]), 1.0)

    def test_same_brand_other_store_still_matches_by_brand(self):
        self.assertGreaterEqual(name_score("LOVES TRAVEL STOP #412", LOVES_999["tags"]), 0.5)

    def test_different_brand_does_not_match(self):
        self.assertLess(name_score("PILOT TRAVEL CENTER #1243", SHELL_AT_EXIT["tags"]), 0.5)


class StateMatcherTests(SimpleTestCase):
    def setUp(self):
        self.matcher = StateMatcher([WOODSHED, SHELL_AT_EXIT, LOVES_412, LOVES_999], [EXIT_283, EXIT_289])

    def test_exact_station_at_the_stated_exit(self):
        m = self.matcher.match("WOODSHED OF BIG CABIN", "I-44, EXIT 283 & US-69", *CITY)
        self.assertEqual((m.precision, m.osm_id), ("station", "node/10"))

    def test_exit_position_when_no_station_name_matches(self):
        m = self.matcher.match("BOBS TRUCK STOP", "I-44, EXIT 283", *CITY)
        self.assertEqual((m.precision, m.osm_id), ("exit", "node/1"))

    def test_store_number_picks_the_right_one_of_two_same_brand_stations(self):
        m = self.matcher.match("LOVES TRAVEL STOP #412", "US-69", *CITY)
        self.assertEqual((m.precision, m.osm_id), ("station", "way/12"))

    def test_nearest_ring_wins_when_only_one_candidate_is_close(self):
        # LOVES_412 is ~2 km from the city center, LOVES_999 ~9 km: the 5 km ring decides.
        m = self.matcher.match("LOVES TRAVEL STOP", "US-69", *CITY)
        self.assertEqual(m.osm_id, "way/12")

    def test_ambiguous_brand_in_the_same_ring_is_refused(self):
        other_loves = {"osm_id": "node/14", "lat": 36.5450, "lng": -95.2000,
                       "tags": {"amenity": "fuel", "brand": "Love's"}}
        matcher = StateMatcher([LOVES_412, other_loves], [])
        self.assertIsNone(matcher.match("LOVES TRAVEL STOP", "US-69", *CITY))

    def test_name_with_different_spacing_matches(self):
        self.assertGreaterEqual(name_score("WOODSHED OF BIG CABIN", {"name": "The Wood Shed"}), 0.5)

    def test_parse_exit_abbreviation(self):
        self.assertEqual(parse_exit("I-35 EXT 138C"), "138C")

    def test_nothing_found_returns_none(self):
        self.assertIsNone(self.matcher.match("UNKNOWN GAS", "SR-28", *CITY))
