"""One-time job: find exact positions for the stations already in the database.

Downloads OpenStreetMap data per state (cached in data/osm_cache/), matches every
station, saves the result to data/station_locations.csv (committed to git) and updates
the database. Afterwards `load_stations` reads that CSV, so nobody has to run this again.
"""

import csv
import time
from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from stations.matching import StateMatcher, haversine_km
from stations.models import FuelStation
from stations.osm import OVERPASS_URLS, fetch_state, split_elements

DATA_DIR = Path(settings.BASE_DIR) / "data"
LOCATIONS_CSV = DATA_DIR / "station_locations.csv"
MAX_DISTANCE_FROM_CITY_KM = 40  # sanity check: a match further away is probably wrong
BBOX_MARGIN_DEG = 0.4           # ~40 km around the outermost stations of a state


def bounding_box(stations) -> tuple[float, float, float, float]:
    """(south, west, north, east) around the stations, with a margin."""
    lats = [s.latitude for s in stations]
    lngs = [s.longitude for s in stations]
    return (
        min(lats) - BBOX_MARGIN_DEG, min(lngs) - BBOX_MARGIN_DEG,
        max(lats) + BBOX_MARGIN_DEG, max(lngs) + BBOX_MARGIN_DEG,
    )


class Command(BaseCommand):
    help = "Find exact station positions from OpenStreetMap and save them to data/station_locations.csv."

    def add_arguments(self, parser):
        parser.add_argument("--states", nargs="*", help="Only these states, e.g. --states OK TX")
        parser.add_argument("--overpass-urls", nargs="+", default=list(OVERPASS_URLS),
                            help="Overpass servers to use, tried in turn when one is busy")
        parser.add_argument("--pause", type=float, default=5.0, help="Seconds between downloads")

    def handle(self, *args, **options):
        by_state = defaultdict(list)
        for station in FuelStation.objects.exclude(latitude__isnull=True):
            by_state[station.state].append(station)
        states = sorted(s.upper() for s in (options["states"] or by_state))

        results = {}  # opis_id -> (lat, lng, precision, osm_id)
        counts = Counter()
        failed_states = []
        self.stdout.write(f"Locating stations in {len(states)} state(s). Downloads are cached in data/osm_cache/.\n")

        for i, state in enumerate(states, 1):
            stations = by_state.get(state, [])
            if not stations:
                continue

            self.stdout.write(f"[{i:>2}/{len(states)}] {state}: {len(stations)} stations")
            cache_file = DATA_DIR / "osm_cache" / f"{state}.json"
            downloaded = not cache_file.exists()
            try:
                data = fetch_state(
                    state, bounding_box(stations), DATA_DIR / "osm_cache",
                    urls=options["overpass_urls"], log=self.stdout.write,
                )
            except RuntimeError as exc:
                self.stderr.write(f"    {state}: SKIPPED, {exc}. Its stations stay at city level; rerun later.")
                failed_states.append(state)
                counts["city"] += len(stations)
                continue

            fuel, exits = split_elements(data)
            self.stdout.write(f"    {state}: map has {len(fuel)} fuel stations and {len(exits)} exits, matching…")
            matcher = StateMatcher(fuel, exits)

            state_counts = Counter()
            for s in stations:
                match = matcher.match(s.name, s.address, s.latitude, s.longitude)
                if match and haversine_km(s.latitude, s.longitude, match.lat, match.lng) > MAX_DISTANCE_FROM_CITY_KM:
                    match = None
                if match:
                    results[s.opis_id] = (match.lat, match.lng, match.precision, match.osm_id)
                    state_counts[match.precision] += 1
                else:
                    state_counts["city"] += 1
            counts.update(state_counts)

            self.stdout.write(
                f"    {state}: done → exact station {state_counts['station']}, "
                f"exit {state_counts['exit']}, city {state_counts['city']}\n"
            )
            if downloaded and i < len(states):
                self.stdout.write(f"    pausing {options['pause']:.0f}s to be polite to the free server…")
                time.sleep(options["pause"])

        self._save(results)
        self._update_database(results)

        total = sum(counts.values())
        self.stdout.write("")
        for precision in ("station", "exit", "city"):
            share = 100 * counts[precision] / total if total else 0
            self.stdout.write(f"{precision:>8}: {counts[precision]:>5}  ({share:.1f}%)")
        self.stdout.write(self.style.SUCCESS(f"Saved {len(results)} positions to {LOCATIONS_CSV}"))
        if failed_states:
            self.stderr.write(
                f"Failed states: {' '.join(failed_states)}. "
                f"Rerun: python manage.py locate_stations --states {' '.join(failed_states)}"
            )

    def _save(self, results):
        # Keep rows for states we didn't process this time, so a partial run never loses data.
        existing = {}
        if LOCATIONS_CSV.exists():
            with LOCATIONS_CSV.open(newline="") as f:
                existing = {int(r["opis_id"]): r for r in csv.DictReader(f)}
        for opis_id, (lat, lng, precision, osm_id) in results.items():
            existing[opis_id] = {
                "opis_id": opis_id, "latitude": f"{lat:.6f}", "longitude": f"{lng:.6f}",
                "precision": precision, "osm_id": osm_id,
            }
        with LOCATIONS_CSV.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["opis_id", "latitude", "longitude", "precision", "osm_id"])
            writer.writeheader()
            writer.writerows(existing[k] for k in sorted(existing))

    def _update_database(self, results):
        stations = list(FuelStation.objects.filter(opis_id__in=results))
        for s in stations:
            s.latitude, s.longitude, s.geo_precision, _ = results[s.opis_id]
        FuelStation.objects.bulk_update(stations, ["latitude", "longitude", "geo_precision"], batch_size=1000)
