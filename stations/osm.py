"""Bulk download of OpenStreetMap data (fuel stations + highway exits) per US state,
through the free Overpass API. Each state is downloaded once and cached on disk,
so the job can be stopped and resumed without downloading anything twice."""

import json
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import requests

# Public Overpass servers serving the same OpenStreetMap data. When one is busy
# (HTTP 429/502/503/504) we move on to the next one.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
USER_AGENT = "fuel-route-api/1.0 (coding assessment; one-time station geocoding)"
BUSY_STATUSES = {429, 502, 503, 504}

# A bounding box (south, west, north, east) is much cheaper for the server than a
# state border ("area") query, and every Overpass server supports it.
QUERY = """
[out:json][timeout:180][bbox:{south:.4f},{west:.4f},{north:.4f},{east:.4f}];
(
  nwr["amenity"="fuel"];
  node["highway"="motorway_junction"]["ref"];
);
out center tags;
"""


@contextmanager
def heartbeat(log, label: str, every: float = 10.0):
    """Print '<label> still waiting… 20s' every few seconds while a slow call runs."""
    stop = threading.Event()
    start = time.monotonic()

    def beat():
        while not stop.wait(every):
            log(f"{label} still waiting… {time.monotonic() - start:.0f}s")

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def describe(response) -> str:
    """Short, readable summary of an unexpected answer, e.g. an HTML error page.
    Overpass error pages put the actual message in the <body>, so we keep only that text."""
    body = response.text.split("<body", 1)[-1]
    text = re.sub(r"<[^>]+>", " ", body)  # drop HTML tags
    text = " ".join(text.split()).removeprefix(">").strip()[:300] or "(empty body)"
    return f"HTTP {response.status_code}, {response.headers.get('Content-Type', '?')}, {text!r}"


def fetch_state(state: str, bbox: tuple[float, float, float, float], cache_dir: Path,
                urls: list[str], attempts: int = 8, log=print) -> dict:
    """Return the Overpass JSON for one state's bounding box (south, west, north, east),
    from the cache if we already have it.

    `urls` is reordered in place so the server that answered goes first next time."""
    cache_file = cache_dir / f"{state}.json"
    if cache_file.exists():
        log(f"    {state}: using cached download ({cache_file.stat().st_size / 1e6:.1f} MB)")
        return json.loads(cache_file.read_text())

    for attempt in range(1, attempts + 1):
        url = urls[(attempt - 1) % len(urls)]  # rotate through the servers
        host = urlparse(url).hostname
        label = f"    {state}: {host}"
        log(f"{label} — downloading (attempt {attempt}/{attempts})…")
        started = time.monotonic()
        try:
            with heartbeat(log, label):
                response = requests.post(
                    url,
                    data={"data": QUERY.format(south=bbox[0], west=bbox[1], north=bbox[2], east=bbox[3])},
                    headers={"User-Agent": USER_AGENT},
                    timeout=(10, 200),  # 10s to connect, 200s to answer
                )
            if response.status_code in BUSY_STATUSES:
                raise requests.HTTPError(f"server busy (HTTP {response.status_code})")
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError:
                raise ValueError(f"answer was not JSON: {describe(response)}") from None
        except (requests.RequestException, ValueError) as exc:
            if attempt == attempts:
                raise RuntimeError(f"all {attempts} attempts failed, last error: {exc}") from exc
            wait = min(5 * attempt, 30)
            log(f"{label} failed: {exc}. Trying the next server in {wait}s.")
            time.sleep(wait)
            continue

        size_mb = len(response.content) / 1e6
        log(f"{label} — got {size_mb:.1f} MB in {time.monotonic() - started:.0f}s")
        if url in urls:  # remember the server that works: try it first for the next state
            urls.remove(url)
            urls.insert(0, url)
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(data))
        return data


def split_elements(data: dict) -> tuple[list[dict], list[dict]]:
    """Turn raw Overpass elements into two simple lists: fuel POIs and highway exits."""
    fuel, exits = [], []
    for el in data.get("elements", []):
        if "lat" in el:
            lat, lng = el["lat"], el["lon"]
        elif "center" in el:  # ways/relations (e.g. a station mapped as a building outline)
            lat, lng = el["center"]["lat"], el["center"]["lon"]
        else:
            continue

        tags = el.get("tags", {})
        item = {"osm_id": f"{el['type']}/{el['id']}", "lat": lat, "lng": lng, "tags": tags}
        if tags.get("amenity") == "fuel":
            fuel.append(item)
        elif tags.get("highway") == "motorway_junction":
            exits.append(item)
    return fuel, exits
