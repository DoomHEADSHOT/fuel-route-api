# Fuel Route API

A Django REST API that plans **where a truck should buy fuel, and how much**, on a trip between two US cities, so the trip costs as little as possible.

- **In:** a start and a finish anywhere in the lower 48 states (`"Chicago, IL"` or `"41.88,-87.63"`).
- **Out:** the route on a map, the fuel stops (station, price, gallons, cost), and the total money spent on fuel.
- **Vehicle:** 500-mile range, 10 miles per gallon, prices from the provided CSV of 8,151 truck stops.
- **Speed:** one call to a free routing API per new trip (~0.6 s), about 10 ms when the trip was asked before.

```
GET /api/route/?start=Chicago, IL&finish=Dallas, TX
```

---

## Quick start (about 2 minutes)

Requires **Python 3.12+** and a free [OpenRouteService](https://openrouteservice.org) API key.

```bash
git clone <this-repo-url> fuel-route-api && cd fuel-route-api
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env              # then put your key in .env: ORS_API_KEY=...
python manage.py migrate
python manage.py load_stations    # loads 6,626 stations from the CSV (~3 s)
python manage.py runserver
```

Then open:

| URL | What you get |
|---|---|
| http://127.0.0.1:8000/map/ | A form and an interactive map: type two cities, see the stops |
| http://127.0.0.1:8000/api/route/?start=Chicago,%20IL&finish=Dallas,%20TX | The JSON API (what Postman calls) |
| http://127.0.0.1:8000/api/ | A short guide to the API with a clickable example |

Run the tests (no API key or network needed, the routing API is mocked):

```bash
python manage.py test        # 62 tests, also run by GitHub Actions on every push
```

---

## Using the API

### Request

`GET /api/route/` with query parameters, or `POST /api/route/` with the same fields as JSON.

| Parameter | Required | Default | Meaning |
|---|---|---|---|
| `start` | yes | | `"City, ST"` (also accepts `Dallas TX`, `Washington, D.C.`) or `"lat,lng"` |
| `finish` | yes | | same format |
| `start_fuel` | no | `1.0` | tank at departure, 0 to 1 (1 = full) |
| `reserve_fuel` | no | `0.1` | never let the tank drop below this (0.1 = 50 miles), like real drivers |
| `stop_cost` | no | `0` | dollar penalty per stop; `0` = cheapest fuel only (see [Stop cost](#stop-cost-why-it-exists)) |

### Response (abridged, values illustrative)

```json
{
  "start":  { "label": "Chicago, IL", "lat": 41.850707, "lng": -87.679209 },
  "finish": { "label": "Dallas, TX",  "lat": 32.789384, "lng": -96.789648 },
  "route":  { "distance_miles": 920.7, "duration_hours": 18.05 },
  "summary": {
    "total_fuel_cost": 136.38,
    "gallons_purchased": 47.07,
    "number_of_stops": 3,
    "total_gallons_used": 92.07,
    "gallons_from_starting_tank": 45.0,
    "starting_tank_price_estimate": 2.897,
    "trip_fuel_cost_estimate": 266.76,
    "explanation": "total_fuel_cost is the exact money spent at the fuel stops (known prices). ..."
  },
  "fuel_stops": [
    {
      "stop": 1,
      "mile": 297.0,
      "station": { "name": "QUIKTRIP #605", "city": "Saint Louis", "state": "MO",
                   "lat": 38.63, "lng": -90.24, "position_precision": "station", "off_route_miles": 0.4 },
      "price_per_gallon": 2.899,
      "gallons": 29.7,
      "cost": 86.1,
      "fuel_on_arrival_gallons": 20.3
    }
  ],
  "map": { "type": "FeatureCollection", "features": ["route line, start, finish, one point per stop"] },
  "map_url": "http://127.0.0.1:8000/map/?start=Chicago%2C+IL&finish=Dallas%2C+TX",
  "meta": { "routing_api_calls": 1, "route_from_cache": false, "stations_along_route": 174, "elapsed_ms": 612.4 }
}
```

- **`total_fuel_cost`** is the exact money paid at the stops. **`trip_fuel_cost_estimate`** adds the fuel burned from the tank the truck started with (its purchase price is unknown, so it is valued at the average price paid on this trip).
- **`map`** is standard GeoJSON (any map library can draw it). **`map_url`** opens it on the built-in map page.
- **`meta`** proves the speed and call-count requirements: `routing_api_calls` is `0` when the route came from the cache.

### Errors

| Status | When | Example |
|---|---|---|
| `400` | the input is invalid | `{"start": ["Unknown US city: 'Atlantis, TX'."]}` |
| `422` | the input is valid but the trip is impossible | a gap between stations longer than one tank |
| `502` | the routing service failed (not the client's fault) | `{"error": "Routing service unreachable: ConnectTimeout"}` |

---

## How it works

```
GET /api/route/?start=...&finish=...
  │
  ├─ 1. serializers.py   validate input; "Chicago, IL" -> coordinates, offline (no API call)
  ├─ 2. services.py      route in cache? use it. Otherwise ONE call to OpenRouteService, then cache it (24 h)
  ├─ 3. corridor.py      which stations are along the road, and at which mile        (~3 ms, no DB query)
  ├─ 4. optimizer.py     where to stop and how many gallons to buy                    (<1 ms)
  └─ 5. services.py      JSON: stops, totals, GeoJSON map, timing
```

### 1. Stations (done once, not per request)
`python manage.py load_stations` cleans the CSV: **8,151 rows -> 6,626 stations**.
- 620 Canadian rows dropped (the task is USA only).
- 905 duplicate rows merged: the same station listed several times with different prices keeps its **lowest** price.
- Each station gets coordinates. The CSV has none, and its addresses look like `I-44, EXIT 283 & US-69`, which normal geocoders handle badly. So positions come from a one-time offline match against OpenStreetMap, saved in `data/station_locations.csv`:
  - **2,789 exact** (the station itself on the map, matched by brand, name and store number),
  - **1,877 at the highway exit** named in the address,
  - the rest at their **city center** (from the ZIP data bundled with the `zipcodes` package).

  Re-running that match is optional (`python manage.py locate_stations`); the result is committed, so setup never calls an external service.

### 2. One routing call
[OpenRouteService](https://openrouteservice.org) with the `driving-hgv` (truck) profile returns the road geometry and distance. Start and finish are geocoded **offline**, so this is the **only** network call. Routes are cached for 24 h: a repeated trip makes **zero** calls. The map page reuses the cached route too.

### 3. Stations along the route
All stations live in memory as numpy arrays with a **KD-tree**. It is built automatically when the server starts (`config/wsgi.py` calls `warm_up()`, about 1 s, together with the offline city lookup), so even the first request is fast. The route is resampled every half mile, and one vectorized query finds, for every station, its distance from the road and its **mile marker** along the trip. A station counts as "on the route" within 2 miles of the road (exact/exit positions) or 8 miles (city-center positions).

### 4. Choosing the stops

**Default: the "fill or not fill" rule.** At each station, in route order:
> Is cheaper fuel within one tank's reach?
> - **yes:** buy only enough to get there (often nothing)
> - **no:** this is the cheapest fuel within reach, so fill the tank

The destination counts as a station selling fuel at $0, so the truck never pays for fuel it doesn't need. For a fixed route this greedy rule is **provably optimal** (Khuller, Malekian & Mestre, *To fill or not to fill*, 2007). "First cheaper station ahead" comes from a monotonic stack, so the plan is **O(n)**.

**Fuel reserve.** A tank of 500 miles with a 50-mile reserve plans exactly like a 450-mile tank that may run down to zero, so the same algorithm stays optimal.

**Verified, not just claimed.** A test compares the result with a brute-force search over every possible purchase on **400 random trips**.

### Stop cost: why it exists
With free stops, the optimal plan can look absurd. On Dallas -> Washington DC it makes **11 stops**, four of them under one gallon (three stations within a mile in Lebanon, TN: +45 gal, +0.1, +0.05). Mathematically that is cheapest, because the model treats stopping as free. In reality a stop costs a truck roughly 10–45 minutes of driving time, about **$15–70** at industry operating costs.

`stop_cost` adds a dollar penalty per stop. The greedy rule is no longer optimal with that, so the planner switches to **dynamic programming** over (station, fuel level in whole miles): for every station and fuel level it keeps the cheapest way to get there. That is O(stations × 500), about 3 ms.

| Dallas -> Washington DC | Stops | Fuel cost |
|---|---|---|
| `stop_cost=0` (default) | 11 | $254.41 |
| `stop_cost=5` | 3 | $260.63 |
| `stop_cost=20` | 2 | $277.15 |

The default is `0` because the brief defines optimal as *cost effective based on fuel prices*. A fleet would set its own value. Tests check the DP against the greedy rule (free stops, 300 random trips) and against brute force (with a stop cost, 300 random trips).

---

## Assumptions

| Topic | Assumption |
|---|---|
| Vehicle | 500-mile range, 10 mpg, so a 50-gallon tank |
| Start | full tank by default (`start_fuel`); trucks don't leave empty |
| Reserve | 10% of the tank (50 miles) by default; the truck arrives with it still in the tank |
| Purchases | any amount can be bought at any station, at the CSV's retail price |
| Duplicate stations | one per OPIS ID, at its lowest listed price |
| Detours | the cost of leaving the highway is not added; each stop shows `off_route_miles` |
| Area | contiguous United States (Alaska and Hawaii are rejected with a clear message) |
| Input | forgiving about format (`Dallas TX`, `Washington. DC`), strict about meaning: unknown cities, missing or invalid states are rejected, never guessed |

---

## Project layout

```
config/                     settings (from environment variables), root URLs
stations/                   the station data
  models.py                 FuelStation: price as Decimal, unique OPIS ID, geo_precision
  geocoding.py              offline city -> coordinates (bundled ZIP data)
  matching.py, osm.py       one-time exact positions from OpenStreetMap
  management/commands/      load_stations, locate_stations
routing/                    the API
  views.py                  thin HTTP layer, maps errors to 400 / 422 / 502
  serializers.py            input validation
  services.py               orchestration, route cache, response shape
  locations.py              "City, ST" / "lat,lng" parsing
  ors.py                    OpenRouteService client (one call, timeouts, clear errors)
  corridor.py               stations along the route (KD-tree)
  optimizer.py              greedy + dynamic programming planners (pure Python, no Django)
  templates/routing/map.html  Leaflet map page
  management/commands/try_route.py  try a trip from the terminal
data/                       the provided CSV, station positions, a sample route
```

The algorithms (`optimizer.py`, `corridor.py`) don't depend on Django, so they are tested directly and fast. Views only do HTTP.

### Handy commands

```bash
python manage.py try_route "Dallas, TX" "Washington, DC" --plan                  # plan in the terminal
python manage.py try_route "Dallas, TX" "Washington, DC" --plan --stop-cost 5    # compare with a stop cost
python manage.py createsuperuser   # then browse stations at /admin/
```

---

## Configuration

All settings come from environment variables (or `.env`, see `.env.example`).

| Variable | Default | Purpose |
|---|---|---|
| `ORS_API_KEY` | (required) | OpenRouteService key |
| `DJANGO_DEBUG` | `False` | `True` for local development |
| `DJANGO_SECRET_KEY` | required when `DEBUG` is off | the app refuses to start without it |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | comma-separated |
| `DATABASE_URL` | SQLite | e.g. `postgres://user:pass@host:5432/fuel` (needs `pip install "psycopg[binary]"`) |
| `REDIS_URL` | in-memory cache | e.g. `redis://localhost:6379/0` (needs `pip install redis`) |
| `ORS_PROFILE` | `driving-hgv` | routing profile |

SQLite is the default so the project runs with zero setup. Requests never query the database (stations are held in memory), so switching to PostgreSQL is a one-line change.

---

## Limitations and next steps

- **Alternative routes:** only one route is evaluated, to respect the one-call requirement. Next: request a few alternatives and pick the cheapest total including extra miles.
- **Detours:** add the cost of the extra miles to reach each station into the optimization.
- **Breaks:** align fuel stops with mandatory driver breaks, where a stop costs almost nothing.
- **Positions:** about 30% of stations still use their city center (two states, Utah and Washington, were not matched). Chain store datasets with store numbers would raise exact matches.
- **Prices:** retail prices from a static CSV. A scheduled job could refresh them, and fleet discount prices could replace retail.
- **Scale:** PostGIS (spatial index) for station search, Redis as a shared cache across workers, and reloading the in-memory station index when prices change (today: restart the server after `load_stations`).

---

## Credits

- Routing: [OpenRouteService](https://openrouteservice.org) (HeiGIT).
- Map data and station positions: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the ODbL.
- City coordinates: the [`zipcodes`](https://pypi.org/project/zipcodes/) package.
- Fuel prices: the CSV provided with the assessment.
