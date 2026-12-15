"""Developer tool: call the routing API once and print what came back.

    python manage.py try_route "Chicago, IL" "Dallas, TX"
    python manage.py try_route "Chicago, IL" "Dallas, TX" --save data/sample_routes/chicago_dallas.json
    python manage.py try_route "Chicago, IL" "Dallas, TX" --plan --stop-cost 5   # skip tiny top-ups
"""

import json
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from routing.corridor import get_station_index
from routing.locations import LocationError, parse_location
from routing.optimizer import NoFeasiblePlan, plan_fuel_stops
from routing.ors import RoutingError, get_routing_client


class Command(BaseCommand):
    help = "Fetch one route from OpenRouteService and print a summary."

    def add_arguments(self, parser):
        parser.add_argument("start")
        parser.add_argument("finish")
        parser.add_argument("--save", type=Path, help="Write the route to a JSON file (test fixture)")
        parser.add_argument("--stations", action="store_true", help="Also list the stations along the route")
        parser.add_argument("--plan", action="store_true", help="Also compute the cheapest fuel stops")
        parser.add_argument("--start-fuel", type=float, default=1.0,
                            help="Starting tank as a fraction, 1.0 = full (default)")
        parser.add_argument("--reserve-fuel", type=float, default=0.1,
                            help="Never let the tank drop below this fraction (default 0.1, like the API)")
        parser.add_argument("--stop-cost", type=float, default=0.0,
                            help="Dollar penalty per stop (default 0 = cheapest fuel, like the API)")

    def handle(self, *args, **options):
        try:
            start = parse_location(options["start"])
            finish = parse_location(options["finish"])
        except LocationError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"Start:  {start.label}  ({start.lat:.4f}, {start.lng:.4f})")
        self.stdout.write(f"Finish: {finish.label}  ({finish.lat:.4f}, {finish.lng:.4f})")
        self.stdout.write("Calling OpenRouteService…")

        started = time.perf_counter()
        try:
            route = get_routing_client().route(start, finish)
        except RoutingError as exc:
            raise CommandError(str(exc)) from exc
        elapsed = time.perf_counter() - started

        hours, minutes = divmod(round(route.duration_seconds / 60), 60)
        self.stdout.write(self.style.SUCCESS(f"Got a route in {elapsed:.2f}s"))
        self.stdout.write(f"  Distance: {route.distance_miles:,.1f} miles")
        self.stdout.write(f"  Driving:  {hours}h {minutes:02d}m")
        self.stdout.write(f"  Points:   {len(route.points):,} along the road")
        self.stdout.write(f"  Fuel needed at 10 mpg: {route.distance_miles / 10:,.1f} gallons")

        if options["save"]:
            options["save"].parent.mkdir(parents=True, exist_ok=True)
            options["save"].write_text(json.dumps({
                "start": start.label,
                "finish": finish.label,
                "distance_miles": route.distance_miles,
                "duration_seconds": route.duration_seconds,
                "points": route.points.round(6).tolist(),
            }))
            self.stdout.write(f"  Saved to {options['save']}")

        if not (options["stations"] or options["plan"]):
            return

        started = time.perf_counter()
        found = get_station_index().along_route(route.points, route.distance_miles)
        elapsed_ms = (time.perf_counter() - started) * 1000

        if options["stations"]:
            self.stdout.write(f"\nStations along the route: {len(found)} (found in {elapsed_ms:.1f} ms)")
            if found:
                gap = max([b.mile - a.mile for a, b in zip(found, found[1:])], default=0)
                self.stdout.write(f"  Largest gap between stations: {gap:.0f} miles")
                self.stdout.write("  Cheapest 10:")
                for s in sorted(found, key=lambda s: s.price)[:10]:
                    self.stdout.write(
                        f"    mile {s.mile:6.1f}  ${s.price:.3f}  {s.name[:32]:32} "
                        f"{s.city}, {s.state}  ({s.geo_precision}, {s.off_route_miles:.1f} mi off road)"
                    )

        if options["plan"]:
            started = time.perf_counter()
            try:
                plan = plan_fuel_stops(
                    found, route.distance_miles,
                    start_fuel_miles=500 * options["start_fuel"],
                    reserve_miles=500 * options["reserve_fuel"],
                    stop_cost=options["stop_cost"],
                )
            except NoFeasiblePlan as exc:
                raise CommandError(str(exc)) from exc
            elapsed_ms = (time.perf_counter() - started) * 1000

            self.stdout.write(
                f"\nFuel plan (start {options['start_fuel']:.0%} tank, reserve {options['reserve_fuel']:.0%}, "
                f"stop cost ${options['stop_cost']:g}, computed in {elapsed_ms:.2f} ms):"
            )
            if not plan.stops:
                self.stdout.write("  No stop needed: the starting fuel covers the whole trip.")
            for stop in plan.stops:
                st = stop.station
                self.stdout.write(
                    f"  mile {stop.mile:6.1f}  {st.name[:30]:30} {st.city}, {st.state}  "
                    f"${stop.price:.3f} x {stop.gallons:5.1f} gal = ${stop.cost:7.2f}"
                )
            self.stdout.write(self.style.SUCCESS(
                f"  Total: ${plan.total_cost:.2f} for {plan.gallons_purchased:.1f} gallons bought "
                f"({plan.total_gallons_used:.1f} gallons used on the whole trip)"
            ))
