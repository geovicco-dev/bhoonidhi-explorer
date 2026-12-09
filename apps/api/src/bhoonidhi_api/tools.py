"""The agent's tools, run in-process. The scene catalogue (STAC over HTTP) is
the only source: the live Bhoonidhi portal is never called here. Quicklook
images still come from the portal, through the /quicklook proxy in main.py,
because the catalogue links to them rather than copying them.

- Places: the same Nominatim search as the palette's @ (geocode.py).
- Scenes: show_scenes (search_catalog here) puts the scenes a search matches
  on the map, over a box or an exact circle, up to 1,000 at a time, newest
  first. count_scenes counts the same search without fetching any scenes.
- What exists: list_products (inventory.py), from bhd's product list.
- Hand-off: the `bhd` commands a user runs on their own machine, under their
  own login, to download. The API never downloads.

Every tool returns plain JSON. The catalogue is updated weekly, so the newest
scenes may be up to a week old.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import math
import re
import shlex
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from bhoonidhi_downloader.sdk import Availability

from . import archive, geocode, names
from .config import settings

# How the handed-off commands start bhd: through uvx, pinned to the release
# they are written for, so they run anywhere uv is installed, with no bhd
# install. The login and saved searches live in ~/.bhoonidhi, so separate
# uvx runs share them. 0.6.0 is the first release with `--prod`, and with
# `Others` for a product whose portal name has no suffix.
BHD = ["uvx", "bhoonidhi-downloader@0.6.0"]

# In a terminal, `query create` and `query download` open a scrolling table
# that waits for q; --plain prints it and exits, so the next command runs.
PLAIN = "--plain"


def sat_args(values: list[str]) -> list[str]:
    """`query create` arguments for `SAT[:SEN[:PROD]]` values: one satellite
    as `--sat SAT --sen SEN --prod PROD`, several as repeated packed `--sat`,
    since `--sen` and `--prod` only go with a single `--sat`."""
    values = list(dict.fromkeys(values))
    if len(values) != 1:
        return [arg for value in values for arg in ("--sat", value)]
    parts = values[0].split(":")
    out = ["--sat", parts[0]]
    for flag, part in zip(("--sen", "--prod"), parts[1:], strict=False):
        if part:
            out += [flag, part]
    return out


def throwaway_slug(label: str, key: str) -> str:
    """A name for a search the handed-off commands save, download from and
    then delete: the readable label plus a short hash of `key`, so different
    searches never share it and the same one always gets it. Lower-case
    letters, digits and hyphens, as `bhd query create --slug` requires."""
    digest = hashlib.sha1(key.encode()).hexdigest()[:6]
    return re.sub(r"[^a-z0-9]+", "-", f"{label}-{digest}".lower()).strip("-")

# Scenes a search returns with its result, newest first: the agent's sample,
# the scene ids a download hands off, and the first pages of the Scenes tab,
# which asks for the rest by page (whole.py).
MAX_SCENES = 1000

# Every satellite and every sensor over an area this large or larger (about
# India's land area), or with no area, across more than this many years, is
# more than the STAC API can count, so such a search is refused before it runs.
WHOLE_COUNTRY_KM2 = 3_000_000
WHOLE_COUNTRY_MAX_YEARS = 20
TOO_WIDE = (
    "This asks for every satellite and every sensor over all of India or everywhere, "
    f"across more than {WHOLE_COUNTRY_MAX_YEARS} years, which is more scenes than the STAC API "
    "can count. Name a satellite, a sensor or a product level (for example Sentinel-2, LISS-3 "
    f"or L2), choose a smaller area such as a state or a city, or search {WHOLE_COUNTRY_MAX_YEARS} "
    "years or less."
)

# Items read per collection when learning which product levels it holds.
# 200 finds 106 of the catalogue's 108 SELECTION values in about 1.5 s over
# every collection; 50 takes 0.5 s but finds only 101.
_LEVEL_SAMPLE = 200

# Date windows one search may carry. A question about one month of each year
# needs one per year, and 120 windows cost about the same as one, so this
# only guards against a runaway model.
_MAX_WINDOWS = 200

_MONTHS = ("January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November", "December")

# Things people routinely ask for that no scene in this catalogue records.
# Named in the system prompt rather than returned with every search: a list
# attached to every result gets recited in every answer, which is noise and
# crowds out what the user asked. The agent needs to know these only when the
# user's words reach for one of them.
NOT_RECORDED = (
    "pass direction (ascending or descending), sun elevation and azimuth, "
    "look angle and off-nadir angle"
)
# The same list for a catalogue whose queryables list no cloud value, as the
# explorer read before cloud values were written.
NOT_RECORDED_WITHOUT_CLOUD = (
    "cloud cover or cloud percentage (offer the quicklook images to judge by "
    "eye), " + NOT_RECORDED
)

# The property holding a scene's cloud percentage as its operator published
# it. A collection's queryables list it when its scenes carry one.
CLOUD_COVER = "eo:cloud_cover"
# Decimals a cloud value is shown with, as Copernicus Data Space shows it.
CLOUD_DECIMALS = 2
# Collection queryables read at once, the first time a search asks for a
# cloud limit, and the tries each read gets when the STAC API answers 429.
_QUERYABLE_READS_AT_ONCE = 8
_QUERYABLE_TRIES = 4
# How long which collections carry a cloud value, and the date of the oldest
# value, are kept before they are read again, in seconds; and how long one
# read of that date may take.
_CLOUD_TTL_S = 3600
_CLOUD_FROM_TIMEOUT_S = 20

# The portal dates acquisitions in Indian time.
IST = ZoneInfo("Asia/Kolkata")

# Item fields the app and the model use; the rest of each item (dozens of raw
# portal fields) stays on the server.
_FIELDS = {
    "include": [
        "id", "collection", "geometry", "assets.thumbnail",
        "properties.datetime", "properties.DOP", "properties.SATELLITE", "properties.SENSOR",
        "properties.SELECTION", "properties.gsd",
        "properties.bhoonidhi:availability", "properties.bhoonidhi:downloadable",
        "properties.PATHNO", "properties.SCENE_NO", "properties.TILE_ID",
        f"properties.{CLOUD_COVER}", "links",
    ],
}

# The keys of a STAC search body that say which scenes match.
_SEARCH_KEYS = ("collections", "bbox", "intersects", "datetime", "filter", "filter-lang")


def today() -> date:
    return datetime.now(IST).date()


# How far back the weekly catalogue update can leave scenes out.
_UPDATE_LAG_DAYS = 7


def _recent_note(windows: list[tuple[date, date]]) -> str:
    """The catalogue's weekly lag, for a search whose dates reach into the
    last week; empty otherwise."""
    if max(e for _, e in windows) >= today() - timedelta(days=_UPDATE_LAG_DAYS):
        return "The STAC API is updated weekly; scenes from the last few days may not be in it yet."
    return ""


def stac_enabled() -> bool:
    return bool(settings.stac_api_url)


def stac_public_url() -> str | None:
    """The STAC API's address for browsers: STAC_PUBLIC_URL, else
    STAC_API_URL, without a trailing slash; None when neither is set."""
    url = (settings.stac_public_url or settings.stac_api_url).rstrip("/")
    return url or None


# How often a request the STAC API turns away as too many (429) is sent, and
# the longest wait between tries, in seconds.
_RATE_LIMIT_TRIES = 4
_RATE_LIMIT_MAX_WAIT_S = 5.0

# Sample reads in flight at once while the catalogue loads.
_LOAD_READS_AT_ONCE = 8


def _retry_after(r: httpx.Response) -> float:
    try:
        wait = float(r.headers.get("retry-after") or 1)
    except ValueError:
        wait = 1.0
    return min(max(wait, 0.0), _RATE_LIMIT_MAX_WAIT_S)


async def _stac(method: str, path: str, json: dict | None = None, timeout: float = 60) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=settings.stac_api_url, timeout=timeout) as client:
        r = await client.request(method, path, json=json)
        for _ in range(_RATE_LIMIT_TRIES - 1):
            if r.status_code != 429:
                break
            await asyncio.sleep(_retry_after(r))
            r = await client.request(method, path, json=json)
        r.raise_for_status()
        return r.json()


# --- the catalogue's collections, with the portal's names -------------------

_catalogue_cache: list[names.Collection] | None = None


def _satellite_of(selection: str, instrument: str) -> str | None:
    """"ResourceSat-2A_LISS4(MX23)_L2" -> "ResourceSat-2A". The instrument
    anchors the split, since product names can contain underscores."""
    at = selection.find(f"_{instrument}")
    return selection[:at] if at > 0 else None


async def catalogue() -> list[names.Collection]:
    """Every collection with the satellite and sensor names `bhd` uses, and the
    product levels it holds. The collection records carry only lower-case
    platform ids and an empty bhoonidhi:products summary, so both are read from
    the collection's own items. Loaded once per process (about 1.5s)."""
    global _catalogue_cache
    if _catalogue_cache is not None:
        return _catalogue_cache
    # The API pages collections (10 by default); ask for all of them.
    raw = (await _stac("GET", "/collections?limit=1000")).get("collections", [])
    gate = asyncio.Semaphore(_LOAD_READS_AT_ONCE)

    async def selections(cid: str) -> list[str] | None:
        """Every SELECTION value in a collection, or None when the read
        failed. One collection can hold several product levels (Sentinel-2
        MSI holds Level-1C and Level-2A), so a sample is taken rather than a
        single item."""
        try:
            async with gate:
                data = await _stac("POST", "/search", json={
                    "collections": [cid], "limit": _LEVEL_SAMPLE,
                    "fields": {"include": ["properties.SELECTION"], "exclude": ["geometry", "assets", "links"]},
                })
        except httpx.HTTPError:
            return None
        seen = ((f.get("properties") or {}).get("SELECTION") for f in data.get("features") or [])
        return list(dict.fromkeys(s for s in seen if s))

    read = await asyncio.gather(*(selections(c["id"]) for c in raw))
    whole = all(sels is not None for sels in read)
    sampled = [sels or [] for sels in read]
    by_platform: dict[str, str] = {}
    for c, sels in zip(raw, sampled, strict=True):
        s = c.get("summaries") or {}
        sat = _satellite_of(sels[0] if sels else "", (s.get("instruments") or [""])[0])
        if sat:
            by_platform[(s.get("platform") or [""])[0]] = sat

    # The portal's own list of products, which is complete where a sample is
    # not. Falls back to the sample when the `bhd` cache is missing.
    from_archive = archive.selections()
    # The portal's satellite names by lower-case platform id, for a collection
    # whose sample read gave nothing.
    portal_names = {name.lower(): name for name in archive.satellites()}

    out = []
    for c, sels in zip(raw, sampled, strict=True):
        s = c.get("summaries") or {}
        platform = (s.get("platform") or [""])[0]
        interval = (((c.get("extent") or {}).get("temporal") or {}).get("interval") or [[None, None]])[0]
        satellite = by_platform.get(platform) or portal_names.get(platform.lower()) or platform.upper()
        sensor = (s.get("instruments") or [""])[0]
        facts = {k: v for k, v in c.items() if k.startswith("bhoonidhi:")}
        facts.update({k: v for k, v in s.items() if k.startswith(("eo:", "sar:"))})
        library = next((lk["href"] for lk in c.get("links") or [] if lk.get("rel") == "describedby"
                        and "/library/sensors/" in str(lk.get("href"))), None)
        if library:
            facts["library"] = library.rsplit("/", 1)[-1]
        out.append(names.Collection(
            id=c["id"],
            platform=platform,
            # A collection with no items borrows the name its siblings use.
            satellite=satellite,
            sensor=sensor,
            gsd_m=min(s.get("gsd") or [], default=None),
            start=(interval[0] or "")[:10] or None,
            end=(interval[1] or "")[:10] or None,
            # The portal's list, plus what the sample saw that the portal
            # no longer lists.
            products=tuple(dict.fromkeys([*from_archive.get(f"{satellite}_{sensor}", ()), *sels])),
            keywords=tuple(c.get("keywords") or ()),
            sensing=c.get("bhoonidhi:sensing"),
            facts=facts,
        ))
    out = await _with_unlisted_bare_products(out, gate)
    # A load with a failed read is used for this call only, so the next call
    # reads the catalogue again instead of keeping the gaps until a restart.
    if whole:
        _catalogue_cache = out
    return out


async def _with_unlisted_bare_products(
    cat: list[names.Collection], gate: asyncio.Semaphore | None = None,
) -> list[names.Collection]:
    """Add the product with no suffix ("IRS-1A_LISS1") to a collection that
    holds named products when its scenes are in the catalogue but neither the
    portal's list nor the sample named it: the portal can drop a product from
    its list and keep serving it."""
    gate = gate or asyncio.Semaphore(_LOAD_READS_AT_ONCE)

    async def holds(c: names.Collection) -> bool:
        bare = f"{c.satellite}_{c.sensor}"
        if bare in c.products or not names.levels(c):
            return False
        try:
            async with gate:
                data = await _stac("POST", "/search", json={
                    "collections": [c.id], "limit": 1,
                    "fields": {"include": ["id"], "exclude": ["geometry", "assets", "links"]},
                    "filter-lang": "cql2-json",
                    "filter": {"op": "=", "args": [{"property": "SELECTION"}, bare]},
                })
        except httpx.HTTPError:
            return False
        return bool(data.get("features"))

    found = await asyncio.gather(*(holds(c) for c in cat))
    return [
        dataclasses.replace(c, products=(*c.products, f"{c.satellite}_{c.sensor}")) if add else c
        for c, add in zip(cat, found, strict=True)
    ]


_cloud_recorded_cache: tuple[float, bool] | None = None


async def cloud_recorded() -> bool:
    """Whether the STAC API's queryables list a cloud value for any
    collection, read at most once an hour. False when the STAC API cannot
    say, so the explorer then behaves as it did before cloud values."""
    global _cloud_recorded_cache
    kept = _cloud_recorded_cache
    if kept is not None and time.monotonic() - kept[0] < _CLOUD_TTL_S:
        return kept[1]
    if not stac_enabled():
        return False
    try:
        data = await _stac("GET", "/queryables", timeout=_CLOUD_FROM_TIMEOUT_S)
    except httpx.HTTPError:
        return False
    found = CLOUD_COVER in (data.get("properties") or {})
    _cloud_recorded_cache = (time.monotonic(), found)
    return found


_cloud_cache: dict[str, tuple[float, bool]] = {}


async def with_cloud_values(collections: list[names.Collection]) -> set[str]:
    """The ids of the collections whose queryables list a cloud value. Each
    collection's queryables are read at most once an hour, and none while
    the STAC API's own queryables list no cloud value. Raises
    httpx.HTTPError when a read fails, so a failure never reads as no
    value."""
    if not await cloud_recorded():
        return set()
    gate = asyncio.Semaphore(_QUERYABLE_READS_AT_ONCE)

    async def read(cid: str) -> None:
        async with gate:
            data = await _queryables(cid)
        listed = CLOUD_COVER in (data.get("properties") or {})
        _cloud_cache[cid] = (time.monotonic(), listed)

    now = time.monotonic()
    stale = [
        c.id for c in collections
        if now - _cloud_cache.get(c.id, (-math.inf, False))[0] >= _CLOUD_TTL_S
    ]
    await asyncio.gather(*(read(cid) for cid in stale))
    return {c.id for c in collections if _cloud_cache[c.id][1]}


async def _queryables(cid: str) -> dict[str, Any]:
    """A collection's queryables, read again after a 429 as its Retry-After
    says."""
    for _ in range(_QUERYABLE_TRIES - 1):
        try:
            return await _stac("GET", f"/collections/{cid}/queryables")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429:
                raise
            await asyncio.sleep(float(exc.response.headers.get("retry-after") or 1))
    return await _stac("GET", f"/collections/{cid}/queryables")


_cloud_from_cache: dict[str, tuple[float, str | None]] = {}


async def _first_cloud_value(cid: str) -> str | None:
    """The date (YYYY-MM-DD) of the collection's oldest scene with a cloud
    value, kept for an hour. None when the STAC API cannot say in time."""
    kept = _cloud_from_cache.get(cid)
    if kept is not None and time.monotonic() - kept[0] < _CLOUD_TTL_S:
        return kept[1]
    try:
        data = await _stac("POST", "/search", timeout=_CLOUD_FROM_TIMEOUT_S, json={
            "collections": [cid], "limit": 1,
            "sortby": [{"field": "properties.datetime", "direction": "asc"}],
            "fields": {
                "include": ["properties.datetime"],
                "exclude": ["geometry", "assets", "links"],
            },
            "filter-lang": "cql2-json",
            "filter": {"op": ">=", "args": [{"property": CLOUD_COVER}, 0]},
        })
    except httpx.HTTPError:
        return None
    first = next(iter(data.get("features") or []), None)
    props = (first or {}).get("properties") or {}
    when = str(props.get("datetime") or "")[:10] or None
    _cloud_from_cache[cid] = (time.monotonic(), when)
    return when


async def cloud_values_from(
    collections: list[names.Collection], start: date,
) -> dict[str, str]:
    """Per satellite, the date its cloud values start, for the satellites
    whose values start after `start`: a search from `start` finds no value
    before that date. Each satellite's earliest date over its collections."""
    firsts = await asyncio.gather(*(_first_cloud_value(c.id) for c in collections))
    out: dict[str, str] = {}
    for c, when in zip(collections, firsts, strict=True):
        if when and (c.satellite not in out or when < out[c.satellite]):
            out[c.satellite] = when
    return {sat: when for sat, when in sorted(out.items()) if when > start.isoformat()}


# --- places ------------------------------------------------------------------


async def resolve_location(name: str) -> dict[str, Any]:
    """The best match for a place name, from the palette's place search."""
    try:
        places = await geocode.search(name, 1)
    except httpx.HTTPError as exc:
        return {"found": False, "query": name, "reason": f"Place search failed: {exc}"}
    if not places:
        return {"found": False, "query": name, "reason": "No place of that name was found."}
    p = places[0]
    b = p["bbox"]
    return {
        "found": True,
        "name": p["detail"] or p["name"],
        "lat": p["lat"],
        "lon": p["lon"],
        "bbox": {"minx": b["west"], "miny": b["south"], "maxx": b["east"], "maxy": b["north"]},
    }


# --- scenes ------------------------------------------------------------------

_EARTH_RADIUS_KM = 6371.0088


def circle_polygon(lon: float, lat: float, radius_km: float, steps: int = 64) -> dict[str, Any]:
    """A circle on the ground as a GeoJSON polygon, for an exact-circle search."""
    d = radius_km / _EARTH_RADIUS_KM
    lat1, lon1 = math.radians(lat), math.radians(lon)
    ring = []
    for i in range(steps):
        b = 2 * math.pi * i / steps
        lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(b))
        lon2 = lon1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(lat1), math.cos(d) - math.sin(lat1) * math.sin(lat2))
        ring.append([round(math.degrees(lon2), 6), round(math.degrees(lat2), 6)])
    ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}


def _area(
    minx: float | None, miny: float | None, maxx: float | None, maxy: float | None,
    lat: float | None, lon: float | None, radius_km: float | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """The search area as a STAC search fragment, or an error message. No
    area at all means the whole catalogue."""
    box = [minx, miny, maxx, maxy]
    has_box = any(v is not None for v in box)
    has_point = lat is not None or lon is not None
    if has_box and has_point:
        return None, "Give the area either as minx, miny, maxx, maxy or as lat, lon, radius_km, not both."
    if has_box:
        if minx is None or miny is None or maxx is None or maxy is None:
            return None, "A box needs all four of minx, miny, maxx, maxy."
        if minx >= maxx or miny >= maxy:
            return None, "The box is inverted: minx must be below maxx and miny below maxy."
        return {"bbox": [minx, miny, maxx, maxy]}, None
    if has_point:
        if lat is None or lon is None:
            return None, "A circle needs both lat and lon."
        r = 10.0 if radius_km is None else radius_km
        if not 1 <= r <= 100:
            return None, "radius_km must be between 1 and 100."
        return {"intersects": circle_polygon(lon, lat, r)}, None
    return None, None


def area_km2(area: dict[str, Any]) -> float:
    """The size of the box around a search area, in km2."""
    if "bbox" in area:
        w, s, e, n = area["bbox"]
    else:
        ring = area["intersects"]["coordinates"][0]
        w, e = min(p[0] for p in ring), max(p[0] for p in ring)
        s, n = min(p[1] for p in ring), max(p[1] for p in ring)
    r = 6371.0088
    return r * r * math.radians(e - w) * abs(math.sin(math.radians(n)) - math.sin(math.radians(s)))


def too_wide(area: dict[str, Any] | None) -> bool:
    """True when a search of every satellite over this area must be refused:
    no area, or one as large as India."""
    return area is None or area_km2(area) >= WHOLE_COUNTRY_KM2


def every_collection(
    cat: list[names.Collection],
    collections: list[names.Collection] | None,
    max_resolution_m: float | None,
) -> bool:
    """True when a search reads the whole catalogue: no satellite, sensor or
    product level chose its collections (`collections` None), and the
    resolution limit, if any, leaves none of them out."""
    if collections is not None and len(collections) < len(cat):
        return False
    asked = cat if collections is None else collections
    return max_resolution_m is None or not any(
        c.gsd_m is not None and c.gsd_m > max_resolution_m for c in asked
    )


def days_covered(windows: list[tuple[date, date]]) -> int:
    """The days a search's date windows cover, both ends included."""
    return sum((e - s).days + 1 for s, e in windows)


def too_broad(
    cat: list[names.Collection],
    collections: list[names.Collection] | None,
    max_resolution_m: float | None,
    area: dict[str, Any] | None,
    windows: list[tuple[date, date]],
) -> bool:
    """True when a search must be refused before it runs: it reads every
    collection, over all of India or everywhere, across more than
    WHOLE_COUNTRY_MAX_YEARS years."""
    return (
        every_collection(cat, collections, max_resolution_m)
        and too_wide(area)
        and days_covered(windows) > round(WHOLE_COUNTRY_MAX_YEARS * 365.25)
    )


def _availability_label(value: Any) -> str | None:
    """Catalogue items store the enum value ("direct_unavailable"); the app
    uses its label ("Archived"). Map through the SDK's enum."""
    try:
        return Availability(value).label
    except ValueError:
        return value if isinstance(value, str) else None


def _availability_value(wanted: str | None) -> tuple[str | None, str | None]:
    """A user's availability word as the catalogue's enum value, or an error.
    Accepts the label ("Ready", "On order"), the enum value itself, and the
    plain words people use for the one that matters."""
    if not wanted:
        return None, None
    key = re.sub(r"[^a-z]", "", wanted.lower())
    plain = {
        "ready": Availability.DIRECT_AVAILABLE,
        "available": Availability.DIRECT_AVAILABLE,
        "downloadable": Availability.DIRECT_AVAILABLE,
        "downloadablenow": Availability.DIRECT_AVAILABLE,
        "now": Availability.DIRECT_AVAILABLE,
    }
    if key in plain:
        return plain[key].value, None
    for member in Availability:
        if key in (re.sub(r"[^a-z]", "", member.value.lower()), re.sub(r"[^a-z]", "", member.label.lower())):
            return member.value, None
    return None, (
        f"{wanted!r} is not an availability the STAC API uses. "
        f"It has {', '.join(m.label for m in Availability)}."
    )


def _area_polygon(area: dict[str, Any]) -> dict[str, Any]:
    """The search area as a polygon, for a containment test. A circle is
    already one; a box becomes its four corners."""
    if "intersects" in area:
        return area["intersects"]
    minx, miny, maxx, maxy = area["bbox"]
    ring = [[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]
    return {"type": "Polygon", "coordinates": [ring]}


def _levels_held(collections: list[names.Collection]) -> list[str]:
    """Every product level the chosen collections hold, once."""
    return list(dict.fromkeys(lv for c in collections for lv in names.levels(c)))


def _no_such_level(resolved: names.Resolved) -> dict[str, Any]:
    held = _levels_held(resolved.collections)
    return {
        "status": "no_such_product_level",
        "error": (
            f"These satellites do not have {', '.join(resolved.missing_products)}."
            if held else
            f"The STAC API does not record product levels for {resolved.collections[0].satellite}."
        ),
        "product_levels": held,
        "hint": "Tell the user which levels exist and ask which they want, or search without a level.",
    }


def unique_items(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items with one copy of each scene, in their order, preferring a
    named product's copy over the "All" collection's."""
    unique: dict[Any, dict[str, Any]] = {}
    for item in features:
        kept = unique.get(item.get("id"))
        if kept is None or str(kept.get("collection") or "").endswith("-all"):
            unique[item.get("id")] = item
    return list(unique.values())


_SENTINEL_TILE = re.compile(r"^T\d{2}[A-Z]{3}$")
# LISS-4 and AWiFS cut one path and row into parts, named by a letter: LISS-4
# into sub-scenes, AWiFS into quadrants A to D or the full scene F.
_SENSORS_WITH_PARTS = ("LIS4", "AWIF")
# AWiFS IDs that spell out the date carry the part after the path and row
# ("R2A_AWIF_-_30-OCT-2026_96_51_C_..."); the other IDs end with it.
_SPELLED_DATE_ID = re.compile(r"^[A-Z0-9]+_[A-Z0-9]+_-_\d{2}-[A-Z]{3}-\d{4}_\d+_\d+_([A-Z])_")


def _grid_number(value: Any) -> int | None:
    try:
        n = int(str(value).strip())
    except ValueError:
        return None
    # The portal writes -999 where a sensor has no path or row.
    return n if n >= 0 else None


def _grid_cell(scene_id: str, p: dict[str, Any]) -> str | None:
    """The scene's place on its sensor's fixed grid, e.g. "LIS3 96/51",
    "LIS4 96/51 C" or "MSI T43RGM". Scenes of one sensor in the same cell
    cover the same ground, whichever satellite took them. None for sensors
    without a fixed grid (VIIRS, AVHRR, Sentinel-1, EOS-04, Cartosat)."""
    sensor = p.get("SENSOR") or ""
    tile = str(p.get("TILE_ID") or "")
    if _SENTINEL_TILE.match(tile):
        return f"{sensor} {tile}"
    path, row = _grid_number(p.get("PATHNO")), _grid_number(p.get("SCENE_NO"))
    if path is None or row is None:
        return None
    if sensor not in _SENSORS_WITH_PARTS:
        return f"{sensor} {path}/{row}"
    spelled = _SPELLED_DATE_ID.match(scene_id)
    part = spelled.group(1) if spelled else scene_id[-1:]
    return f"{sensor} {path}/{row} {part}"


def _operator_record(item: dict[str, Any]) -> dict[str, Any] | None:
    """The scene's `via` link, the operator's own record of it, as href and
    title; None when the scene has none."""
    links = item.get("links") or []
    via = next((x for x in links if x.get("rel") == "via" and x.get("href")), None)
    return {"href": via["href"], "title": via.get("title")} if via else None


def _item_to_scene(item: dict[str, Any]) -> dict[str, Any]:
    p = item.get("properties") or {}
    thumb = (item.get("assets") or {}).get("thumbnail") or {}
    geom = item.get("geometry")
    return {
        "id": item.get("id"),
        "collection": item.get("collection"),
        "satellite": p.get("SATELLITE"),
        "sensor": p.get("SENSOR"),
        "selection": p.get("SELECTION"),
        "date_of_pass": p.get("DOP") or (p.get("datetime") or "")[:10],
        "availability": _availability_label(p.get("bhoonidhi:availability")),
        "downloadable": p.get("bhoonidhi:downloadable"),
        "gsd_m": p.get("gsd"),
        # The operator's cloud percentage, and the operator's record of the
        # scene that states it.
        "cloud_cover": p.get(CLOUD_COVER),
        "operator_record": _operator_record(item),
        "footprint": geom if (geom or {}).get("type") == "Polygon" else None,
        # Portal-hosted; fetched through the /quicklook proxy.
        "quicklook_url": thumb.get("href"),
        "grid_cell": _grid_cell(str(item.get("id") or ""), p),
    }


def _unknown_names(resolved: names.Resolved, cat: list[names.Collection]) -> dict[str, Any]:
    return {
        "status": "unknown_name",
        "error": f"Not a satellite or sensor in the STAC API: {', '.join(resolved.unknown)}.",
        "satellites": names.satellites(cat),
        "hint": ("Ask the user which of these they meant, or call list_products for their sensors. When the word "
                 "names a kind of data rather than a satellite or sensor (hyperspectral, lidar), read_library page "
                 "not-in-archive says whether the archive holds it and where to find it."),
    }


def _windows(
    start_date: str | None, end_date: str | None, date_windows: list[dict[str, str]] | None,
) -> tuple[list[tuple[date, date]], str | None]:
    """The date windows a search covers, as (start, end) pairs.

    One window is the ordinary case. Several express a question one range
    cannot: "May of each year for ten years" is eleven Mays, not one span from
    the first May to the last, which would also return every June through
    April in between. The catalogue tests them in a single query, and 120
    windows cost the same as one.

    Giving date_windows makes start_date and end_date redundant, so they are
    optional; a model that sends only the windows must not be answered with a
    missing-argument error it has to guess its way out of.
    """
    raw = date_windows or ([{"start_date": start_date, "end_date": end_date}]
                           if start_date or end_date else [])
    if not raw:
        return [], "Give a date range (start_date and end_date) or date_windows."
    out: list[tuple[date, date]] = []
    for w in raw:
        s, e = w.get("start_date"), w.get("end_date")
        if not s or not e:
            return [], "Every date window needs a start_date and an end_date."
        try:
            pair = (date.fromisoformat(s), date.fromisoformat(e))
        except (TypeError, ValueError) as exc:
            return [], f"Use YYYY-MM-DD dates ({exc})."
        if pair[1] < pair[0]:
            return [], f"end_date {e} is before start_date {s}."
        out.append(pair)
    if len(out) > _MAX_WINDOWS:
        return [], f"At most {_MAX_WINDOWS} date windows; {len(out)} were given."
    return sorted(out), None


def _window_filter(windows: list[tuple[date, date]]) -> dict[str, Any] | None:
    """Several windows as one CQL2 clause. A single window needs none: the
    search's own datetime range already says it."""
    if len(windows) < 2:
        return None
    return {"op": "or", "args": [
        {"op": "t_intersects", "args": [
            {"property": "datetime"},
            {"interval": [f"{s.isoformat()}T00:00:00Z", f"{e.isoformat()}T23:59:59Z"]},
        ]}
        for s, e in windows
    ]}


def _windows_said(windows: list[tuple[date, date]]) -> str:
    """The windows as the answer should state them: "May 2016, May 2017, …"
    collapses to "May of 2016 to 2026" only when every window is the same
    month, which is the case worth naming."""
    if len(windows) == 1:
        return f"{windows[0][0].isoformat()} to {windows[0][1].isoformat()}"
    firsts = {(s.month, e.month) for s, e in windows}
    if len(firsts) == 1:
        (m1, m2) = next(iter(firsts))
        span = _MONTHS[m1 - 1] if m1 == m2 else f"{_MONTHS[m1 - 1]} to {_MONTHS[m2 - 1]}"
        return f"{span} of {windows[0][0].year} to {windows[-1][1].year}, {len(windows)} windows"
    return ", ".join(f"{s.isoformat()} to {e.isoformat()}" for s, e in windows)


def _nothing_found(
    collections: list[names.Collection], windows: list[tuple[date, date]],
    cloud_from: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Why a search came back empty, when the collection records say why.

    A satellite that stopped before the dates asked for, or launched after
    them, is the usual cause, and the catalogue already records each
    collection's date coverage. Without this the answer can only say "no
    scenes found", which reads as if the area were never imaged.

    `cloud_from` is each satellite's first date with a cloud value. A cloud
    limit finds nothing for a satellite whose values start after the dates
    asked for, so each such satellite gets its own reason, apart from the
    one about its first scene.
    """
    asked_from, asked_to = windows[0][0], max(e for _, e in windows)
    reasons = []
    starts_late: set[str] = set()
    for c in collections:
        name = f"{c.satellite} {c.sensor}"
        if c.end and c.end < asked_from.isoformat():
            reasons.append(f"{name} has nothing after {c.end}")
        elif c.start and c.start > asked_to.isoformat():
            reasons.append(f"{name} starts on {c.start}")
            starts_late.add(c.satellite)
    for satellite, since in sorted((cloud_from or {}).items()):
        if since <= asked_to.isoformat() or satellite in starts_late:
            continue
        firsts = [c.start for c in collections if c.satellite == satellite and c.start]
        reason = f"{satellite} cloud values start on {since}"
        if firsts and min(firsts) < since:
            reason += ", though its scenes go back further"
        reasons.append(reason)
    if not reasons:
        return None
    return {
        "why_empty": reasons,
        "hint": "Say this reason in the answer; do not report an empty result on its own.",
    }


def _why_nothing_can_match(
    coarser: list[names.Collection],
    no_cloud: list[names.Collection],
    filtered: bool,
    max_resolution_m: float | None,
) -> list[str]:
    """Why a resolution or cloud limit left no collection to search: per
    satellite when satellites were named, else in one line."""
    if filtered:
        return [
            *(f"{c.satellite} {c.sensor} is {c.gsd_m:g} m at its finest"
              for c in coarser),
            *(f"{c.satellite} {c.sensor} has no cloud value in the STAC API"
              for c in no_cloud),
        ]
    if not no_cloud:
        finest = min(c.gsd_m for c in coarser if c.gsd_m is not None)
        return [
            f"no satellite in the STAC API is finer than {max_resolution_m:g} m; "
            f"the finest is {finest:g} m"
        ]
    if not coarser:
        return ["no satellite in the STAC API has a cloud value"]
    return [
        f"no satellite in the STAC API is finer than {max_resolution_m:g} m "
        "and has a cloud value"
    ]


@dataclasses.dataclass(frozen=True)
class _Asked:
    """A search request read and checked: the ground, the dates, the names
    resolved against the catalogue, and the collections the search reads."""

    cat: list[names.Collection]
    windows: list[tuple[date, date]]
    area: dict[str, Any] | None
    resolved: names.Resolved
    chosen: list[names.Collection] | None
    wanted_availability: str | None
    max_resolution_m: float | None
    max_cloud_pct: float | None
    covers_area: bool


async def _ask(
    start_date: str | None,
    end_date: str | None,
    minx: float | None,
    miny: float | None,
    maxx: float | None,
    maxy: float | None,
    lat: float | None,
    lon: float | None,
    radius_km: float | None,
    satellite: str | None,
    sensor: str | None,
    max_resolution_m: float | None,
    max_cloud_pct: float | None,
    product_level: str | None,
    availability: str | None,
    covers_area: bool | None,
    date_windows: list[dict[str, str]] | None,
) -> _Asked | dict[str, Any]:
    """The request show_scenes and count_scenes share, or the result that
    answers it without searching (a bad argument, an unknown name, too broad)."""
    windows, problem = _windows(start_date, end_date, date_windows)
    if problem:
        return {"status": "invalid_request", "error": problem}
    area, problem = _area(minx, miny, maxx, maxy, lat, lon, radius_km)
    if problem:
        return {"status": "invalid_request", "error": problem}
    wanted_availability, problem = _availability_value(availability)
    if problem:
        return {"status": "invalid_request", "error": problem}
    if max_cloud_pct is not None and not 0 <= max_cloud_pct <= 100:
        return {
            "status": "invalid_request",
            "error": f"max_cloud_pct ({max_cloud_pct:g}) must be between 0 and 100.",
        }

    cat = await catalogue()
    resolved = names.resolve(satellite, sensor, cat, product_level)
    if resolved.unknown:
        return _unknown_names(resolved, cat)
    if not resolved.collections:
        return {
            "status": "no_such_combination",
            "error": f"None of the satellites named ({satellite}) carries the sensor {sensor}.",
            "sensors": sorted({c.sensor for c in names.resolve(satellite, None, cat).collections}),
        }
    if resolved.missing_products and not resolved.selections:
        return _no_such_level(resolved)

    # The collections the search reads: the ones named, else the ones that
    # hold a product level named, else every collection.
    if satellite or sensor:
        chosen: list[names.Collection] | None = resolved.collections
    elif resolved.selections:
        chosen = resolved.holders
    else:
        chosen = None
    if too_broad(cat, chosen, max_resolution_m, area, windows):
        return {
            "status": "too_broad",
            "error": TOO_WIDE,
            "hint": "Explain this to the user and ask which satellite, sensor, product level or smaller "
                    "area they want. Do not search.",
        }
    return _Asked(cat, windows, area, resolved, chosen, wanted_availability, max_resolution_m, max_cloud_pct,
                  bool(covers_area))


def _with_missing_levels(result: dict[str, Any], asked: _Asked) -> dict[str, Any]:
    """A note naming the levels asked for that these satellites do not carry.
    A result with nothing to note has no note."""
    if asked.resolved.missing_products and result.get("status") not in ("none_cover_the_area", "too_broad", "error"):
        result["note"] = result.get("note", "") + (
            f" {', '.join(asked.resolved.missing_products)} is not a level these satellites carry; "
            f"they have {', '.join(_levels_held(asked.resolved.collections))}."
        )
    if "note" in result:
        note = str(result.pop("note")).strip()
        if note:
            result["note"] = note
    return result


async def search_catalog(
    start_date: str | None = None,
    end_date: str | None = None,
    minx: float | None = None,
    miny: float | None = None,
    maxx: float | None = None,
    maxy: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float | None = None,
    satellite: str | None = None,
    sensor: str | None = None,
    max_resolution_m: float | None = None,
    max_cloud_pct: float | None = None,
    product_level: str | None = None,
    availability: str | None = None,
    covers_area: bool | None = None,
    date_windows: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The scenes a search matches, for the map: the model's show_scenes."""
    asked = await _ask(start_date, end_date, minx, miny, maxx, maxy, lat, lon, radius_km, satellite, sensor,
                       max_resolution_m, max_cloud_pct, product_level, availability, covers_area, date_windows)
    if isinstance(asked, dict):
        return asked
    result = await run_search(
        asked.cat, asked.windows, asked.area,
        collections=asked.chosen,
        selections=asked.resolved.selections,
        wanted_availability=asked.wanted_availability,
        max_resolution_m=asked.max_resolution_m,
        max_cloud_pct=asked.max_cloud_pct,
        covers_area=asked.covers_area,
        product_words=asked.resolved.products,
        reasons_from=asked.resolved.collections,
    )
    return _with_missing_levels(result, asked)


async def count_scenes(
    start_date: str | None = None,
    end_date: str | None = None,
    minx: float | None = None,
    miny: float | None = None,
    maxx: float | None = None,
    maxy: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float | None = None,
    satellite: str | None = None,
    sensor: str | None = None,
    max_resolution_m: float | None = None,
    max_cloud_pct: float | None = None,
    product_level: str | None = None,
    availability: str | None = None,
    covers_area: bool | None = None,
    date_windows: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """How many scenes a search matches, without fetching them: the same
    request show_scenes takes, so the same arguments put them on the map."""
    asked = await _ask(start_date, end_date, minx, miny, maxx, maxy, lat, lon, radius_km, satellite, sensor,
                       max_resolution_m, max_cloud_pct, product_level, availability, covers_area, date_windows)
    if isinstance(asked, dict):
        return asked
    return _with_missing_levels(await run_count(asked), asked)


@dataclasses.dataclass(frozen=True)
class _Body:
    """A catalogue search as the STAC API takes it, and what went into it."""

    body: dict[str, Any]
    clauses: list[dict[str, Any]]
    coarser: list[names.Collection]
    # True only when the resolution or cloud limit itself left nothing to search.
    nothing_can_match: bool
    want_cover: bool
    # The collections left out for having no cloud value, and the ones searched.
    no_cloud: list[names.Collection]
    searched: list[names.Collection]


async def _search_body(
    cat: list[names.Collection],
    windows: list[tuple[date, date]],
    area: dict[str, Any] | None,
    *,
    collections: list[names.Collection] | None,
    selections: list[str] | tuple[str, ...] = (),
    whole_ids: list[str] | tuple[str, ...] = (),
    wanted_availability: str | None = None,
    max_resolution_m: float | None = None,
    max_cloud_pct: float | None = None,
    covers_area: bool = False,
) -> _Body:
    """The STAC search for a request. A cloud limit searches only the
    collections whose scenes carry a cloud value; raises httpx.HTTPError when
    the STAC API cannot say which do."""
    start, end = windows[0][0], max(e for _, e in windows)

    # A collection's record lists every resolution its scenes have, so one
    # coarser than the limit throughout cannot match and is left out of the
    # search. The STAC API would otherwise read each of its scenes to find
    # none: with no satellite named, "finer than 5 m" took 76 s on the live
    # STAC API, past its 60-second limit. The gsd filter below stays for the
    # collections that hold several resolutions.
    asked = collections if collections is not None else cat
    coarser = [
        c for c in asked
        if max_resolution_m is not None and c.gsd_m is not None and c.gsd_m > max_resolution_m
    ]
    # A cloud limit searches only the collections whose scenes carry a
    # cloud value, as their queryables say.
    no_cloud: list[names.Collection] = []
    if max_cloud_pct is not None:
        carrying = await with_cloud_values([c for c in asked if c not in coarser])
        no_cloud = [c for c in asked if c not in coarser and c.id not in carrying]
    searched = [c for c in asked if c not in coarser and c not in no_cloud]

    body: dict[str, Any] = {
        **(area or {}),
        "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z",
        "limit": MAX_SCENES,
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        "fields": _FIELDS,
    }
    # With no satellite named, every collection loaded at start.
    body["collections"] = [c.id for c in searched]

    # Everything the catalogue can narrow server-side, as one CQL2 filter.
    clauses: list[dict[str, Any]] = []
    if (window_clause := _window_filter(windows)) is not None:
        clauses.append(window_clause)
    if max_resolution_m is not None:
        clauses.append({"op": "<=", "args": [{"property": "gsd"}, max_resolution_m]})
    if max_cloud_pct is not None:
        clauses.append({"op": "<=", "args": [{"property": CLOUD_COVER}, max_cloud_pct]})
    if selections:
        # Exact SELECTION values, not a `like`: "%SLC" would also match RSLC,
        # GSLC and Strip-SLC, which are different products.
        by_selection = {"op": "in", "args": [{"property": "SELECTION"}, list(selections)]}
        clauses.append(
            {"op": "or", "args": [{"op": "in", "args": [{"property": "collection"}, list(whole_ids)]}, by_selection]}
            if whole_ids else by_selection
        )
    if wanted_availability:
        clauses.append({"op": "=", "args": [{"property": "bhoonidhi:availability"}, wanted_availability]})
    want_cover = bool(covers_area) and area is not None
    if want_cover and area is not None:
        clauses.append({"op": "s_contains", "args": [{"property": "geometry"}, _area_polygon(area)]})
    if clauses:
        body["filter-lang"] = "cql2-json"
        body["filter"] = clauses[0] if len(clauses) == 1 else {"op": "and", "args": clauses}
    return _Body(body, clauses, coarser, bool(coarser or no_cloud) and not searched, want_cover, no_cloud, searched)


async def run_search(
    cat: list[names.Collection],
    windows: list[tuple[date, date]],
    area: dict[str, Any] | None,
    *,
    collections: list[names.Collection] | None,
    selections: list[str] | tuple[str, ...] = (),
    whole_ids: list[str] | tuple[str, ...] = (),
    wanted_availability: str | None = None,
    max_resolution_m: float | None = None,
    max_cloud_pct: float | None = None,
    covers_area: bool = False,
    product_words: list[str] | tuple[str, ...] = (),
    reasons_from: list[names.Collection] | None = None,
) -> dict[str, Any]:
    """One catalogue search, shared by the agent's show_scenes and the
    query form. `collections` None means every collection. `selections`
    keeps only those exact SELECTION values, except in the collections
    listed in `whole_ids`, which are searched whole: a query can ask for
    Sentinel-2's Level-2A and every LISS-4 product at once. `max_cloud_pct`
    searches only the collections whose scenes carry a cloud value, and the
    result names the satellites left out. When more scenes match than are
    returned, the STAC API counts them all: the result's count, oldest and
    by_satellite cover every match."""
    filtered = collections is not None
    try:
        built = await _search_body(
            cat, windows, area, collections=collections, selections=selections, whole_ids=whole_ids,
            wanted_availability=wanted_availability, max_resolution_m=max_resolution_m,
            max_cloud_pct=max_cloud_pct, covers_area=covers_area,
        )
    except httpx.HTTPError as exc:
        return {"status": "error", "error": f"STAC API queryables read failed: {exc}"}
    body, clauses, coarser = built.body, built.clauses, built.coarser
    nothing_can_match, want_cover = built.nothing_can_match, built.want_cover
    no_cloud, searched = built.no_cloud, built.searched
    start = windows[0][0]

    if nothing_can_match:
        # Every collection is coarser than the limit: nothing can match, and
        # an empty collection list would make the STAC API search them all.
        data: dict[str, Any] = {"features": [], "links": []}
    else:
        try:
            data = await _stac("POST", "/search", json=body)
        except httpx.HTTPError as exc:
            return {"status": "error", "error": f"STAC API search failed: {exc}"}

    # Asking for whole-area cover and getting nothing usually means no single
    # scene is that big, not that there is no imagery. Say so with the number
    # that do overlap, so the answer is never a bare empty result.
    overlapping: int | None = None
    if want_cover and not nothing_can_match and not data.get("features"):
        loose = {k: v for k, v in body.items() if k != "filter"}
        rest = [c for c in clauses if c.get("op") != "s_contains"]
        if rest:
            loose["filter"] = rest[0] if len(rest) == 1 else {"op": "and", "args": rest}
        else:
            loose.pop("filter-lang", None)
        try:
            found = (await _stac("POST", "/search", json=loose)).get("features", [])
            overlapping = len({f.get("id") for f in found})
        except httpx.HTTPError:
            overlapping = None

    # The catalogue files some scenes under two products (every scene in
    # NovaSAR's "All" collection is also under a named NovaSAR product;
    # ResourceSat-1 LISS-4 MX23 repeats MONO), so one scene can come back
    # twice. Keep one copy, preferring the named product over "All".
    scenes = [_item_to_scene(i) for i in unique_items(data.get("features", []))]
    # The catalogue reports no match count; a "next" link means there are more.
    more = any(link.get("rel") == "next" for link in data.get("links", []))
    by_id = {c.id: c for c in cat}
    per_sat = Counter(
        f"{by_id[s['collection']].satellite} {by_id[s['collection']].sensor}" if s["collection"] in by_id
        else str(s["collection"])
        for s in scenes
    )
    result: dict[str, Any] = {
        "status": "ok",
        "source": "catalogue",
        "searched": _said(collections, windows, area, selections, product_words, wanted_availability, want_cover,
                          max_cloud_pct),
        "returned": len(scenes),
        "count": f"{len(scenes):,}+" if more else len(scenes),
        "more_available": more,
        "availability_summary": dict(Counter(s["availability"] or "Unknown" for s in scenes)),
        "by_satellite": dict(per_sat.most_common()),
        "note": _recent_note(windows),
        "scenes": scenes,
    }
    # The search itself, so the Scenes tab can ask for this result's counts
    # and its other pages (whole.py). None when nothing could be searched.
    result["search"] = None if nothing_can_match else {k: body[k] for k in _SEARCH_KEYS if k in body}
    await _cloud_notes(result, max_cloud_pct, no_cloud, searched, start)
    if not more:
        result["total"] = len(scenes)
    if want_cover and not nothing_can_match and not scenes:
        result["status"] = "none_cover_the_area"
        result["note"] = (
            "No single scene covers the whole area. "
            + (f"{overlapping} scenes overlap part of it. " if overlapping else "")
            + "A smaller area, or a satellite with a wider swath, may be covered by one scene; "
            "several scenes together covering the area is not something this app can do yet."
        )
        result["overlapping"] = overlapping
    if scenes:
        result["newest"] = scenes[0]["date_of_pass"]
        result["oldest"] = scenes[-1]["date_of_pass"]
    elif nothing_can_match:
        result.update({
            "why_empty": _why_nothing_can_match(
                coarser, no_cloud, filtered, max_resolution_m),
            "hint": "Say this reason in the answer; do not report an empty result on its own.",
        })
    elif (why := _nothing_found(
            reasons_from if reasons_from is not None else collections or cat,
            windows, result.get("cloud_values_from"))) is not None:
        result.update(why)
    elif result["search"] is not None and not want_cover and (why := await _why_none_here(result["search"])) is not None:
        result.update(why)
    if more and result["search"] is not None:
        counted = await _count_matches(result["search"], by_id)
        if counted is None:
            result["note"] += f" Only the newest {len(scenes):,} are shown; narrow the dates or area to see older ones."
        elif counted["status"] == "too_broad":
            return {"status": "too_broad", "error": TOO_BIG_TO_COUNT, "hint": TOO_BIG_HINT}
        else:
            result.update(count=counted["total"], total=counted["total"], by_satellite=counted["by_satellite"])
            if counted["oldest"]:
                result["oldest"] = counted["oldest"]
            whole = await _availability_counts(result["search"])
            if whole is not None:
                result["availability_summary"] = whole
            else:
                # Read from each scene returned, when the STAC API cannot count it.
                result["availability_of_newest"] = result.pop("availability_summary")
                result["note"] += f" availability_of_newest covers only the newest {len(scenes):,} scenes."
            result["note"] += (
                f" All {counted['total']:,} are in the Scenes tab, newest first; its date window and "
                "satellite rows reach every one of them, and the map shows the ones chosen there."
            )
    return result


TOO_BIG_TO_COUNT = (
    "This search matches more scenes than the STAC API can count in its time limit. "
    "Name a satellite or a sensor, or choose a smaller area or a shorter span of dates."
)
TOO_BIG_HINT = "Explain this to the user and ask how they want to narrow the search. Do not search again unchanged."


async def _count_matches(search: dict[str, Any], by_id: dict[str, names.Collection]) -> dict[str, Any] | None:
    """Every scene a search matches, counted by the STAC API: the total, the
    oldest date (as a scene's date of pass) and the count per satellite and
    sensor. {"status": "too_broad"} when the STAC API cannot count it in its
    time limit; None when it cannot be reached."""
    try:
        data = await _stac("POST", "/aggregate", timeout=75, json={
            **search, "aggregations": ["total_count", "datetime_min", "collection_frequency"]})
    except httpx.HTTPStatusError as exc:
        return {"status": "too_broad"} if exc.response.status_code == 400 else None
    except httpx.HTTPError:
        return None
    got = {a["name"]: a for a in data.get("aggregations") or []}
    oldest = (got.get("datetime_min") or {}).get("value")
    return {
        "status": "ok",
        "total": (got.get("total_count") or {}).get("value", 0),
        "oldest": _pass_date(oldest),
        "by_satellite": _per_collection(got.get("collection_frequency"), by_id),
    }


def _pass_date(stamp: str | None) -> str | None:
    """An RFC 3339 time as a scene's date of pass, "05-Mar-2017"."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).strftime("%d-%b-%Y") if stamp else None


def _per_collection(agg: dict[str, Any] | None, by_id: dict[str, names.Collection]) -> dict[str, int]:
    """Scenes per satellite and sensor from a collection_frequency count."""
    # NovaSAR's "All" collection repeats scenes of the named NovaSAR products;
    # it counts only for a satellite none of whose named collections has
    # scenes in this search.
    named: Counter[str] = Counter()
    covered: set[str] = set()
    catch_all: list[tuple[str, str, int]] = []
    for b in (agg or {}).get("buckets") or []:
        c = by_id.get(b["key"])
        label = f"{c.satellite} {c.sensor}" if c else str(b["key"])
        satellite = c.satellite if c else label
        if str(b["key"]).endswith("-all"):
            catch_all.append((satellite, label, b["frequency"]))
        else:
            named[label] += b["frequency"]
            covered.add(satellite)
    for satellite, label, n in catch_all:
        if satellite not in covered:
            named[label] += n
    return dict(named.most_common())


# A count spanning this many months or fewer is split by month, a longer one
# by year.
_COUNT_BY_MONTH_UP_TO = 24

SHOW_HINT = (
    "Answer with these numbers. If the user then says yes or asks to see these scenes, call show_scenes with the "
    "same arguments."
)


async def _count_with(search: dict[str, Any], clause: dict[str, Any]) -> int | None:
    """How many scenes the search matches with one more filter clause."""
    body = {**search, "filter-lang": "cql2-json",
            "filter": {"op": "and", "args": [search["filter"], clause]} if search.get("filter") else clause}
    try:
        data = await _stac("POST", "/aggregate", timeout=75, json={**body, "aggregations": ["total_count"]})
    except httpx.HTTPError:
        return None
    got = {a["name"]: a for a in data.get("aggregations") or []}
    return (got.get("total_count") or {}).get("value")


async def run_count(asked: _Asked) -> dict[str, Any]:
    """Every scene a search matches, counted by the STAC API without fetching
    any: the total, the oldest and newest, and the split by satellite, by
    product, by month or year, and by availability."""
    try:
        built = await _search_body(
            asked.cat, asked.windows, asked.area, collections=asked.chosen, selections=asked.resolved.selections,
            wanted_availability=asked.wanted_availability, max_resolution_m=asked.max_resolution_m,
            max_cloud_pct=asked.max_cloud_pct, covers_area=asked.covers_area,
        )
    except httpx.HTTPError as exc:
        return {"status": "error", "error": f"STAC API queryables read failed: {exc}"}
    out: dict[str, Any] = {
        "status": "ok",
        "searched": _said(asked.chosen, asked.windows, asked.area, asked.resolved.selections,
                          asked.resolved.products, asked.wanted_availability, built.want_cover,
                          asked.max_cloud_pct),
        "note": _recent_note(asked.windows),
    }
    start, end = asked.windows[0][0], max(e for _, e in asked.windows)
    if built.nothing_can_match:
        out.update(count=0, why_empty=_why_nothing_can_match(
            built.coarser, built.no_cloud, asked.chosen is not None, asked.max_resolution_m,
        ), hint="Say this reason in the answer; do not report an empty result on its own.")
        return out

    await _cloud_notes(out, asked.max_cloud_pct, built.no_cloud, built.searched, start)
    search = {k: built.body[k] for k in _SEARCH_KEYS if k in built.body}
    by_month = (end.year - start.year) * 12 + end.month - start.month + 1 <= _COUNT_BY_MONTH_UP_TO
    try:
        data = await _stac("POST", "/aggregate", timeout=75, json={
            **search,
            "aggregations": ["total_count", "datetime_min", "datetime_max", "datetime_frequency",
                             "collection_frequency", "platform_selection_datetime_frequency"],
            "datetime_frequency_interval": "month" if by_month else "year",
        })
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 400:
            return {"status": "too_broad", "error": TOO_BIG_TO_COUNT, "hint": TOO_BIG_HINT}
        return {"status": "error", "error": f"STAC API count failed: {exc}"}
    except httpx.HTTPError as exc:
        return {"status": "error", "error": f"STAC API count failed: {exc}"}
    got = {a["name"]: a for a in data.get("aggregations") or []}
    total = (got.get("total_count") or {}).get("value", 0)
    out["count"] = total
    if not total:
        if (why := _nothing_found(asked.resolved.collections, asked.windows, out.get("cloud_values_from"))) is not None:
            out.update(why)
        elif (why := await _why_none_here(search)) is not None:
            out.update(why)
        return out

    by_product: Counter[str] = Counter()
    by_level: Counter[str] = Counter()
    holder = {s: c for c in asked.cat for s in c.products}
    # A product the catalogue's lists miss still starts with its satellite and
    # sensor; the longest such start wins.
    starts = sorted(asked.cat, key=lambda c: -len(f"{c.satellite}_{c.sensor}"))

    def level(selection: str) -> str:
        c = holder.get(selection) or next(
            (c for c in starts if selection.startswith(f"{c.satellite}_{c.sensor}")), None)
        return names.level_of(c, selection) if c is not None else ""

    for platform in (got.get("platform_selection_datetime_frequency") or {}).get("buckets") or []:
        for product in platform.get("buckets") or []:
            by_product[str(product["key"]).replace("_", " ")] += product["frequency"]
            if lv := level(str(product["key"])):
                by_level[lv] += product["frequency"]
    periods = {
        str(b["key"])[:7 if by_month else 4]: b["frequency"]
        for b in (got.get("datetime_frequency") or {}).get("buckets") or [] if b.get("frequency")
    }
    out.update({
        "oldest": _pass_date((got.get("datetime_min") or {}).get("value")),
        "newest": _pass_date((got.get("datetime_max") or {}).get("value")),
        "by_satellite": _per_collection(got.get("collection_frequency"), {c.id: c for c in asked.cat}),
        "by_product": dict(by_product.most_common()),
        "by_month" if by_month else "by_year": periods,
    })
    by_sat = out["by_satellite"]
    if len(by_sat) > 1 and len(by_level) > 1:
        # Each level's scenes across every satellite counted.
        out["by_level"] = dict(by_level.most_common())
    if not asked.wanted_availability:
        if (whole := await _availability_counts(search)) is not None:
            out["availability"] = whole
    out["hint"] = SHOW_HINT
    return out


async def _why_none_here(search: dict[str, Any]) -> dict[str, Any] | None:
    """Why a search over an area found nothing: whether the same satellites,
    products and dates have scenes anywhere else. None when the search had no
    area or the STAC API could not count it."""
    if "bbox" not in search and "intersects" not in search:
        return None
    anywhere = {k: v for k, v in search.items() if k not in ("bbox", "intersects")}
    try:
        data = await _stac("POST", "/aggregate", timeout=75, json={
            **anywhere, "aggregations": ["total_count", "datetime_max"]})
    except httpx.HTTPError:
        return None
    got = {a["name"]: a for a in data.get("aggregations") or []}
    total = (got.get("total_count") or {}).get("value") or 0
    newest = _pass_date((got.get("datetime_max") or {}).get("value"))
    reason = (
        f"{total:,} scenes match the same satellites, products and dates elsewhere"
        + (f", the newest on {newest}" if newest else "")
        + ", and none of them covers this area"
        if total else
        "no scene in the catalogue matches these satellites, products and dates anywhere"
    )
    return {"why_empty": [reason], "hint": "Say this reason in the answer; do not report an empty result on its own."}


async def _availability_counts(search: dict[str, Any]) -> dict[str, int] | None:
    """Every scene a search matches, counted per availability by the STAC API;
    None when one of the counts failed."""
    values = list(Availability)
    counted = await asyncio.gather(*(
        _count_with(search, {"op": "=", "args": [{"property": "bhoonidhi:availability"}, a.value]})
        for a in values
    ))
    if any(n is None for n in counted):
        return None
    return {a.label: n for a, n in zip(values, counted, strict=True) if n}


def _said(
    collections: list[names.Collection] | None,
    windows: list[tuple[date, date]],
    area: dict[str, Any] | None,
    selections: list[str] | tuple[str, ...],
    product_words: list[str] | tuple[str, ...],
    wanted_availability: str | None,
    want_cover: bool,
    max_cloud_pct: float | None = None,
) -> dict[str, Any]:
    """What a search covered, in the words an answer repeats."""
    said: dict[str, Any] = {
        "satellites": sorted({f"{c.satellite} {c.sensor}" for c in collections or []})
        if collections is not None else "all",
        "dates": _windows_said(windows),
        "area": "circle" if area and "intersects" in area else "box" if area else "everywhere",
    }
    if selections:
        said["product_level"] = list(product_words)
    if len(windows) > 1:
        # The windows themselves, so an answer can say what it covered and a
        # check can see how the question was read.
        said["date_windows"] = [{"start_date": s.isoformat(), "end_date": e.isoformat()} for s, e in windows]
    if wanted_availability:
        said["availability"] = _availability_label(wanted_availability)
    if max_cloud_pct is not None:
        said["max_cloud_pct"] = max_cloud_pct
    if want_cover:
        said["covers_area"] = True
    return said


async def _cloud_notes(
    result: dict[str, Any],
    max_cloud_pct: float | None,
    no_cloud: list[names.Collection],
    searched: list[names.Collection],
    start: date,
) -> None:
    """For a search with a cloud limit: the satellites left out for having no
    cloud value, and the date each searched satellite's cloud values start
    when that is after the search's first date."""
    if max_cloud_pct is None:
        return
    if no_cloud and searched:
        result["left_out"] = {
            "reason": "no cloud value in the STAC API",
            "satellites": sorted({c.satellite for c in no_cloud}),
        }
    if searched and (since := await cloud_values_from(searched, start)):
        result["cloud_values_from"] = since


# --- hand-off ----------------------------------------------------------------


async def bhd_command(
    start_date: str,
    end_date: str,
    satellite: str | None = None,
    sensor: str | None = None,
    minx: float | None = None,
    miny: float | None = None,
    maxx: float | None = None,
    maxy: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
    radius_km: float | None = None,
    scene_ids: list[str] | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Build the commands a user runs locally to save this search, download,
    and delete the saved search."""
    if not satellite and not sensor:
        return {"status": "invalid_request", "error": "Name the satellite (and optionally the sensor) to download."}
    area, problem = _area(minx, miny, maxx, maxy, lat, lon, radius_km)
    if problem or not area:
        return {"status": "invalid_request", "error": problem or "bhd needs an area: a box or a circle."}
    cat = await catalogue()
    resolved = names.resolve(satellite, sensor, cat)
    if resolved.unknown:
        return _unknown_names(resolved, cat)
    if not resolved.collections:
        return {"status": "no_such_combination", "error": f"{satellite} does not carry the sensor {sensor}."}

    create = [*BHD, "query", "create", start_date, end_date]
    create += sat_args([f"{c.satellite}:{c.sensor}" for c in resolved.collections])
    if "intersects" in area:
        create += ["--lat", str(lat), "--lon", str(lon), "--radius", str(10.0 if radius_km is None else radius_km)]
    else:
        create += ["--minx", str(minx), "--maxx", str(maxx), "--miny", str(miny), "--maxy", str(maxy)]
    if name:
        create += ["--name", name]
    slug = throwaway_slug(f"search-{start_date}", shlex.join(create))
    create += ["--slug", slug, PLAIN]
    download = [*BHD, "query", "download", slug, "--out", "./bhoonidhi", PLAIN]
    if scene_ids:
        download += ["--select", ",".join(scene_ids)]
    return {
        "steps": [
            {"what": "Log in with your own Bhoonidhi account (once)", "command": shlex.join([*BHD, "auth", "login"])},
            {"what": "Save this search", "command": shlex.join(create)},
            {"what": "Download", "command": shlex.join(download)},
            {"what": "Delete the saved search", "command": shlex.join([*BHD, "query", "rm", slug])},
        ],
        "note": (
            "Runs on your machine under your login. bhd searches the live portal, "
            "so it can also find scenes newer than the STAC API has. Only Ready scenes "
            "download straight away; Archived ones may need a request on the portal first."
        ),
    }


# --- what the model sees -----------------------------------------------------

# A full scene list is large; the model gets the counts and a few scenes (for
# ids it may pass to bhd_command), while the browser gets every scene.
_MODEL_SAMPLE = 10
# A sample scene's fields, besides its cloud value.
_SAMPLE_KEYS = ("id", "date_of_pass", "selection", "availability")


def cloud_shown(value: float) -> float | int:
    """A cloud value as people see it: at most two decimals, no trailing
    zeros (43.4018931589477 -> 43.4, 0.0 -> 0). Filters use the stored value."""
    shown = round(float(value), CLOUD_DECIMALS)
    return int(shown) if shown.is_integer() else shown


def _sample(scene: dict[str, Any]) -> dict[str, Any]:
    """A scene as the model's sample, with its cloud value, where it has one,
    as `cloud_pct`, the name saying it is a percentage."""
    out = {k: scene.get(k) for k in _SAMPLE_KEYS}
    if scene.get("cloud_cover") is not None:
        out["cloud_pct"] = cloud_shown(scene["cloud_cover"])
    return out


def for_model(name: str, result: Any) -> str:
    """A tool result as the text the model reads."""
    if name in SHOWING and isinstance(result, dict) and "scenes" in result:
        slim = {k: v for k, v in result.items() if k not in ("scenes", "search")}
        if isinstance(slim.get("count"), str) and "oldest" in slim:
            # A count that reads "N+" could not be made: "oldest" is then the
            # oldest scene shown, not the oldest match.
            slim["oldest_shown"] = slim.pop("oldest")
        slim["sample_scenes"] = [_sample(s) for s in result["scenes"][:_MODEL_SAMPLE]]
        if not result["scenes"]:
            slim["map"] = "Nothing matched, so the map still shows the scenes it showed before this search."
        return json.dumps(slim, default=str)
    return json.dumps(result, default=str)


# --- registry ---------------------------------------------------------------

Tool = Callable[..., Awaitable[dict[str, Any]]]

_AREA = {
    "minx": {"type": "number", "description": "West longitude (box)"},
    "miny": {"type": "number", "description": "South latitude (box)"},
    "maxx": {"type": "number", "description": "East longitude (box)"},
    "maxy": {"type": "number", "description": "North latitude (box)"},
    "lat": {"type": "number", "description": "Centre latitude (circle)"},
    "lon": {"type": "number", "description": "Centre longitude (circle)"},
    "radius_km": {"type": "number", "description": "Circle radius in km, 1 to 100 (circle)"},
}
_DATES = {
    "start_date": {"type": "string", "description": "YYYY-MM-DD"},
    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
}
_NAMES = {
    "satellite": {
        "type": "string",
        "description": "Satellite name exactly as the user wrote it, e.g. 'resourcesat-2a', "
        "'Sentinel-2', 'Landsat 8 and 9'. Omit for every satellite.",
    },
    "sensor": {
        "type": "string",
        "description": "Sensor exactly as the user wrote it, e.g. 'LISS-4', 'AWiFS', 'SAR', or a kind of sensor or "
                       "part of the spectrum, e.g. 'thermal', 'optical', 'microwave', 'near infrared'. Optional; "
                       "omit it when the user asks for all or every satellite.",
    },
}


def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


# The cloud limit of show_scenes and count_scenes, offered only while the STAC
# API has cloud values.
_CLOUD_LIMIT = {
    "max_cloud_pct": {
        "type": "number",
        "description": "Optional. Keep scenes with at most this much cloud, "
                       "in percent.",
    },
}


def registry(cloud: bool = True) -> tuple[list[dict], dict[str, Tool]]:
    """Tool specs for the model and their implementations, by name. Without a
    catalogue (STAC_API_URL empty) only the place lookup is offered. With
    `cloud` False (no cloud value in the STAC API) show_scenes and count_scenes
    are offered without their cloud limit, as before cloud values."""
    specs = [
        _spec(
            "resolve_location",
            "Turn a place name into a centre point and bounding box. Call this "
            "before searching when the user names a place.",
            {"name": {"type": "string", "description": "Place name, e.g. 'Shillong'"}},
            ["name"],
        ),
    ]
    impls: dict[str, Tool] = {"resolve_location": resolve_location}
    if not stac_enabled():
        return specs, impls
    # Imported here because inventory and library import this module.
    from . import inventory, library

    search_args = {
        **_DATES,
        **_AREA,
        **_NAMES,
        # Keep this name and description short: as "max_gsd_m" with a
        # sentence of explanation, it stopped gpt-oss from calling the
        # tool at all.
        "max_resolution_m": {
            "type": "number",
            "description": "Optional. Keep scenes at or finer than this, in metres.",
        },
        **(_CLOUD_LIMIT if cloud else {}),
        "product_level": {
            "type": "string",
            "description": "Optional. Product level as the user wrote it, e.g. 'Level-2A', "
                           "'L2A', 'GRD', 'SLC', 'RSLC'. Only scenes of that level come back.",
        },
        "availability": {
            "type": "string",
            "description": "Optional. 'Ready' for scenes that can be downloaded now, "
                           "'On order' for scenes that must be ordered first.",
        },
        "covers_area": {
            "type": "boolean",
            "description": "Optional. True when the user wants scenes covering the WHOLE "
                           "area, not scenes that only overlap part of it.",
        },
        "date_windows": {
            "type": "array",
            "description": "Optional. Use INSTEAD of start_date/end_date when the user asks "
                           "for a repeating period rather than one continuous span: 'May of "
                           "each year for the last 10 years' is 10 windows, one per May, NOT "
                           "2016-05-01 to 2026-05-31. Same for a season each year.",
            "items": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    }
    specs += [
        _spec(
            "show_scenes",
            "Put the scenes a search matches on the map, newest first, with every match counted: the "
            "Scenes tab reaches all of them however many there are. Use it when the user wants to see "
            "scenes: they ask in any words to show, find, load, plot, map or browse them, say yes to "
            "your offer to show them, type a search on its own ('Sentinel-2 over Delhi in August "
            "2026'), or filter or narrow the scenes already on the map ('only the Ready ones', "
            "'filter to the sensors finer than 10 m'). It replaces the scenes on the map; a "
            "question about the scenes already shown ('why isn't Sentinel-1C there?') is answered "
            "with count_scenes, never with this. "
            "Give the area as a box (minx, miny, maxx, maxy) or a circle (lat, lon, radius_km). Pass "
            "satellite, sensor and product level names exactly as the user wrote them; the catalogue "
            "resolves them.",
            search_args,
            ["start_date", "end_date"],
        ),
        _spec(
            "count_scenes",
            "Count the scenes a search matches without putting anything on the map: the total, the "
            "oldest and newest, and the split by satellite, product, month or year, and availability. "
            "Use it for questions about whether there is imagery or how much ('is there', 'how many', "
            "'how far back', 'what is available'), and for questions about the scenes already on the "
            "map ('why isn't Sentinel-1C there?', 'how many of them are Ready?'). It takes the same "
            "arguments as show_scenes, so the same arguments then put those scenes on the map.",
            search_args,
            ["start_date", "end_date"],
        ),
        _spec(
            "list_products",
            "What the archive offers, without searching or touching the map: each satellite, sensor "
            "and product with its resolution, its dates, its access and how many scenes the catalogue "
            "holds. Use it for which satellites, sensors or products exist, which are finer than a "
            "resolution, which are free, or what a product is. It only answers; when the same message "
            "also asks to filter, show or find scenes, call show_scenes in the same turn. Every "
            "argument is optional.",
            {
                **_NAMES,
                "max_resolution_m": {
                    "type": "number",
                    "description": "Optional. Only products at or finer than this, in metres.",
                },
                "product": {
                    "type": "string",
                    "description": "Optional. Product words as the user wrote them, e.g. 'tiles', 'L2A', 'GRD'.",
                },
                "access": {
                    "type": "string",
                    "description": "Optional. 'free', 'on order' or 'paid'.",
                },
            },
            [],
        ),
        _spec(
            "bhd_command",
            "Produce the commands the user runs on their own computer to save a "
            "search and download scenes with their own Bhoonidhi login. Use this "
            "whenever the user wants to download or order; this service does not "
            "download anything itself.",
            {
                **_DATES,
                **_AREA,
                **_NAMES,
                "scene_ids": {"type": "array", "items": {"type": "string"},
                              "description": "Optional: only these scenes"},
                "name": {"type": "string", "description": "Optional name for the saved search"},
            },
            ["start_date", "end_date"],
        ),
        _spec(
            "read_library",
            "Read the remote sensing reference pages the STAC API publishes, with their sources. "
            "Use it for every question about how remote sensing works or what something means: a "
            "kind of sensor (optical, radar, thermal), bands and wavelengths, resolution, revisit, "
            "product levels (L1C and L2A: processing-levels; GRD, SLC and NISAR's levels: sar-products), "
            "which data suits a use such as floods or crops, data the archive does not hold (page "
            "not-in-archive), and the tools around the archive. Give a page id from the list below, or "
            "a satellite or sensor name for that sensor's bands or radar band, what each of its "
            "products is and its uses, with sources. "
            + _library_pages(),
            {"page": {"type": "string", "description": "A page id, or a satellite or sensor name"}},
            ["page"],
        ),
    ]
    impls.update({
        "show_scenes": search_catalog,
        "count_scenes": count_scenes,
        "list_products": inventory.list_products,
        "bhd_command": bhd_command,
        "read_library": library.read_library,
    })
    return specs, impls


def _library_pages() -> str:
    """The library's pages for the read_library description, from the index
    read at start."""
    from . import library

    listed = library.topics()
    if not listed:
        return "The page list is still loading; give the topic in a few words."
    return "Page ids: " + ", ".join(p["id"] for p in listed) + "."


# Tool names earlier versions used, by the name the model knows them by now:
# saved conversations replay them as memory.
RENAMED = {"search_catalog": "show_scenes", "list_collections": "list_products"}

# The tools whose results put scenes on the map, under every name they had.
SHOWING = frozenset({"show_scenes", "search_catalog"})
