import csv
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from stations.models import FuelStation

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
}

DEFAULT_CSV = Path(settings.BASE_DIR) / "data" / "fuel-prices-for-be-assessment.csv"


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

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations.values(), batch_size=1000)

        duplicates = total - skipped_non_us - len(stations)
        self.stdout.write(f"Rows read:            {total}")
        self.stdout.write(f"Skipped (not US):     {skipped_non_us}")
        self.stdout.write(f"Merged duplicates:    {duplicates}")
        self.stdout.write(self.style.SUCCESS(f"Stations loaded:      {len(stations)}"))
