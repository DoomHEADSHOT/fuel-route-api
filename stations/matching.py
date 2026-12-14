"""Match a station from the CSV to an exact position in OpenStreetMap data.

Pure functions, no database and no network, so every rule here is easy to unit-test.

Strategy, from most to least precise:
  1. "station": a fuel station on the map whose name/brand (or store number) matches,
     searched next to the stated exit if there is one, otherwise around the city.
  2. "exit":    the highway exit from the address ("I-44, EXIT 283").
  3. "city":    the city center (the caller's fallback, not decided here).
"""

import re
from dataclasses import dataclass

from scipy.spatial import cKDTree

from stations.geo import EARTH_RADIUS_KM, chord_for, haversine_km, to_xyz

# Words that describe *what* a place is, not *which* place it is.
GENERIC_WORDS = {
    "TRAVEL", "CENTER", "CENTERS", "CENTRE", "STOP", "STOPS", "STOPPING", "PLAZA",
    "STORE", "STORES", "TRUCK", "TRUCKSTOP", "AUTO", "CONVENIENCE", "FOOD", "FOODS",
    "MART", "MARKET", "SHOP", "FUEL", "FUELS", "GAS", "STATION", "INC", "LLC", "CO",
    "THE", "OF", "AND", "COUNTRY", "DISCOUNT", "AVAILABLE", "OIL", "PETROLEUM",
}

# Different spellings of the same brand -> one canonical token.
BRAND_ALIASES = [
    (r"\bLOVE ?S\b", "LOVES"),
    (r"\bFLYING J\b", "FLYINGJ"),
    (r"\bKWIK TRIP\b", "KWIKTRIP"),
    (r"\bKWIK STAR\b", "KWIKSTAR"),
    (r"\bCIRCLE K\b", "CIRCLEK"),
    (r"\bKUM (?:AND )?GO\b", "KUMGO"),
    (r"\bQUIK ?TRIP\b", "QUIKTRIP"),
    (r"\bRACE ?TRAC\b", "RACETRAC"),
    (r"\bROAD RANGER\b", "ROADRANGER"),
    (r"\bTRAVELCENTERS OF AMERICA\b", "TA"),
    (r"\bPILOT FLYINGJ\b", "PILOT FLYINGJ"),
]

STATION_RADIUS_NEAR_EXIT_KM = 2.5   # fuel POIs we accept as "at this exit"
EXIT_SEARCH_RADIUS_KM = 30.0        # how far from the city center an exit may be
CITY_SEARCH_RADIUS_KM = (5.0, 10.0, 25.0)  # search outward: closest ring with a clear answer wins
SAME_PLACE_KM = 1.0                 # two candidates closer than this = same spot
MIN_NAME_SCORE = 0.5


@dataclass
class Match:
    lat: float
    lng: float
    precision: str      # "station" or "exit"
    osm_id: str
    score: float


# ---------- text helpers ----------

def _clean(text: str) -> str:
    text = text.upper().replace("&", " AND ").replace("'", "").replace("’", "")
    text = re.sub(r"[^A-Z0-9 ]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pattern, replacement in BRAND_ALIASES:
        text = re.sub(pattern, replacement, text)
    return text


def name_tokens(text: str) -> set[str]:
    """'LOVES TRAVEL STOP #412' -> {'LOVES'}; numbers and generic words are dropped."""
    return {
        t for t in _clean(text).split()
        if t not in GENERIC_WORDS and not t.isdigit() and len(t) > 1
    }


def store_number(name: str) -> str | None:
    """'KWIK TRIP #796' -> '796'."""
    m = re.search(r"#\s*(\d+)", name)
    if not m:
        return None
    return m.group(1).lstrip("0") or None


def parse_exit(address: str) -> str | None:
    """'I-44, EXIT 283 & US-69' -> '283';  'I-75, EXIT 144-B' -> '144B'."""
    m = re.search(r"\bEXI?T\s*#?\s*(\d+)\s*-?\s*([A-Z])?\b", address.upper())
    if not m:
        return None
    return m.group(1).lstrip("0") + (m.group(2) or "")


def normalize_exit_ref(ref: str) -> list[str]:
    """OSM exit refs look like '283', '144B', '144 B' or '283A;283B'."""
    refs = []
    for part in ref.upper().split(";"):
        part = re.sub(r"[^0-9A-Z]", "", part).lstrip("0")
        if part:
            refs.append(part)
    return refs


def _numeric(ref: str) -> str:
    return re.match(r"\d*", ref).group(0)


# ---------- scoring ----------

def name_score(station_name: str, poi_tags: dict) -> float:
    """How well a map POI's name/brand matches the station name, 0..1."""
    poi_text = " ".join(poi_tags.get(k, "") for k in ("name", "brand", "operator"))
    poi = name_tokens(poi_text)
    ours = name_tokens(station_name)

    number = store_number(station_name)
    if number:
        poi_numbers = {store_number("#" + poi_tags.get("ref", ""))}
        poi_numbers |= set(re.findall(r"\d+", poi_tags.get("name", "")))
        if number in poi_numbers and ours & poi:
            return 1.0  # same brand AND same store number: certain

    if not ours or not poi:
        return 0.0

    # Same letters, different spacing: 'WOODSHED OF BIG CABIN' vs 'The Wood Shed'.
    poi_compact = "".join(sorted(poi, key=len, reverse=True)) + "|" + "".join(_clean(poi_text).split())
    first_words = "".join(_clean(station_name).split()[:2])
    if len(first_words) >= 6 and first_words in poi_compact:
        return 0.85
    longest = max(ours, key=len)
    if len(longest) >= 6 and longest in "".join(_clean(poi_text).split()):
        return 0.85

    # Name/brand only (no store number confirmation): capped at 0.9, so a
    # store-number match (1.0) always wins over a same-brand station nearby.
    coverage = 0.9 * len(ours & poi) / len(ours)
    first_word = _clean(station_name).split()[0] if _clean(station_name) else ""
    brand_hit = 0.8 if first_word in poi and first_word not in GENERIC_WORDS else 0.0
    return max(coverage, brand_hit)


# ---------- geometry ----------

class PointIndex:
    """Fast 'what is within X km of here?' over a list of {lat, lng, ...} dicts."""

    def __init__(self, items: list[dict]):
        self.items = items
        self.tree = cKDTree(to_xyz([i["lat"] for i in items], [i["lng"] for i in items])) if items else None

    def within(self, lat: float, lng: float, km: float) -> list[dict]:
        if self.tree is None:
            return []
        idx = self.tree.query_ball_point(to_xyz(lat, lng)[0], chord_for(km, EARTH_RADIUS_KM))
        return [self.items[i] for i in idx]


# ---------- the matcher ----------

class StateMatcher:
    """Holds one state's OSM data and matches that state's stations against it."""

    def __init__(self, fuel_pois: list[dict], exits: list[dict]):
        self.fuel = PointIndex(fuel_pois)
        self.exits = PointIndex(exits)

    def find_exit(self, exit_ref: str, city_lat: float, city_lng: float) -> dict | None:
        candidates = self.exits.within(city_lat, city_lng, EXIT_SEARCH_RADIUS_KM)
        exact = [e for e in candidates if exit_ref in normalize_exit_ref(e["tags"].get("ref", ""))]
        if not exact:  # station says '144', map has '144A'/'144B' (or the reverse)
            exact = [
                e for e in candidates
                if _numeric(exit_ref) in {_numeric(r) for r in normalize_exit_ref(e["tags"].get("ref", ""))}
            ]
        if not exact:
            return None
        return min(exact, key=lambda e: haversine_km(city_lat, city_lng, e["lat"], e["lng"]))

    def _best_poi(self, name: str, candidates: list[dict], anchor: tuple[float, float]):
        scored = [(name_score(name, p["tags"]), p) for p in candidates]
        scored = [(s, p) for s, p in scored if s >= MIN_NAME_SCORE]
        if not scored:
            return None

        top_score = max(s for s, _ in scored)
        best = [p for s, p in scored if s == top_score]
        best.sort(key=lambda p: haversine_km(anchor[0], anchor[1], p["lat"], p["lng"]))

        # Several equally good matches far apart (e.g. 6 Circle Ks in one city): we can't
        # tell which one it is, so we refuse rather than guess.
        if len(best) > 1 and haversine_km(best[0]["lat"], best[0]["lng"], best[1]["lat"], best[1]["lng"]) > SAME_PLACE_KM:
            return None
        return top_score, best[0]

    def match(self, name: str, address: str, city_lat: float, city_lng: float) -> Match | None:
        exit_ref = parse_exit(address)
        exit_node = self.find_exit(exit_ref, city_lat, city_lng) if exit_ref else None

        if exit_node:
            near_exit = self.fuel.within(exit_node["lat"], exit_node["lng"], STATION_RADIUS_NEAR_EXIT_KM)
            found = self._best_poi(name, near_exit, (exit_node["lat"], exit_node["lng"]))
            if found:
                score, poi = found
                return Match(poi["lat"], poi["lng"], "station", poi["osm_id"], score)
            return Match(exit_node["lat"], exit_node["lng"], "exit", exit_node["osm_id"], 0.0)

        # No exit in the address: search in growing rings around the city center.
        # Stop at the first ring that has any candidate: a clear match there wins,
        # an ambiguous one (several same-brand stations) means we give up.
        for radius in CITY_SEARCH_RADIUS_KM:
            around_city = self.fuel.within(city_lat, city_lng, radius)
            if not any(name_score(name, p["tags"]) >= MIN_NAME_SCORE for p in around_city):
                continue
            found = self._best_poi(name, around_city, (city_lat, city_lng))
            if found:
                score, poi = found
                return Match(poi["lat"], poi["lng"], "station", poi["osm_id"], score)
            return None
        return None
