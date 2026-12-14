import csv
from collections import Counter
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from stations.geocoding import US_STATES, geocode_city
from stations.models import FuelStation

DEFAULT_CSV = Path(settings.BASE_DIR) / "data" / "fuel-prices-for-be-assessment.csv"
LOCATIONS_CSV = Path(settings.BASE_DIR) / "data" / "station_locations.csv"


def read_exact_locations(path: Path) -> dict[int, tuple[float, float, str]]:
    """Positions found by `locate_stations` (OpenStreetMap). Empty if the file doesn't exist."""
    if not path.exists():
        return {}
    with path.open(newline="") as f:
        return {
            int(r["opis_id"]): (float(r["latitude"]), float(r["longitude"]), r["precision"])
            for r in csv.DictReader(f)
        }


class Command(BaseCommand):
    help = "Load fuel stations from the CSV: keep US only, one row per station (lowest price)."

    def add_arguments(self, parser):
        parser.add_argument("--path", type=Path, default=DEFAULT_CSV)

    def handle(self, *args, **options):
        path = options["path"]
        if not path.exists():
            raise CommandError(f"CSV not found: {path}")

        stations = {}  # opis_id -> FuelStation (cheapest row seen so far)
        total = skipped_non_us = 0

        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                total += 1
                state = row["State"].strip().upper()
                if state not in US_STATES:
                    skipped_non_us += 1
                    continue

                opis_id = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"]).quantize(Decimal("0.001"))

                current = stations.get(opis_id)
                if current is None or price < current.price:
                    stations[opis_id] = FuelStation(
                        opis_id=opis_id,
                        name=row["Truckstop Name"].strip(),
                        address=row["Address"].strip(),
                        city=row["City"].strip(),
                        state=state,
                        rack_id=int(row["Rack ID"]),
                        price=price,
                    )

        # Best position available: exact (from station_locations.csv), else city center.
        exact = read_exact_locations(LOCATIONS_CSV)
        precision_counts = Counter()
        for station in stations.values():
            if station.opis_id in exact:
                station.latitude, station.longitude, station.geo_precision = exact[station.opis_id]
            elif coords := geocode_city(station.city, station.state):
                station.latitude, station.longitude = coords
                station.geo_precision = FuelStation.GeoPrecision.CITY
            else:
                self.stderr.write(f"  no coordinates for {station.city}, {station.state}")
            precision_counts[station.geo_precision] += 1

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations.values(), batch_size=1000)

        duplicates = total - skipped_non_us - len(stations)
        self.stdout.write(f"Rows read:            {total}")
        self.stdout.write(f"Skipped (not US):     {skipped_non_us}")
        self.stdout.write(f"Merged duplicates:    {duplicates}")
        for precision, count in precision_counts.most_common():
            self.stdout.write(f"  position '{precision}': {count}")
        self.stdout.write(self.style.SUCCESS(f"Stations loaded:      {len(stations)}"))
