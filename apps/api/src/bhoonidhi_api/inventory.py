"""What the archive holds, product by product: the list behind the agent's
list_products, which answers "which sensors are finer than 5 m" or "what
products does NISAR have" without a search and without touching the map.

The products, their resolution, dates and access come from `bhd`'s product
list, the same one the query form offers (query.archive_list). How many
scenes the catalogue holds of each comes from the STAC API's counts, read one
collection at a time in the background (about 90 s for the whole archive) and
again once a day.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import httpx

from . import names, query, tools

log = logging.getLogger("bhoonidhi_api")

# Scenes in the catalogue by (collection id, SELECTION value), and when they
# were counted (time.time()); None until the first count finishes.
_counts: dict[tuple[str, str], int] = {}
_counted_at: float | None = None

# Collections counted at once, and how often the archive is counted again.
_COUNT_AT_ONCE = 4
RECOUNT_EVERY_S = 24 * 3600

# More products than this, with nothing named to narrow them, are listed by
# satellite instead.
_LIST_UP_TO = 40

ACCESS = {
    "DirectDownload": "free, downloads with a Bhoonidhi login",
    "OnOrder": "must be ordered on the portal first",
    "Priced": "paid",
}
# The words people use for each access, by the access they mean.
_ACCESS_WORDS = {
    "DirectDownload": ("free", "open", "direct", "download", "ready"),
    "OnOrder": ("order",),
    "Priced": ("paid", "priced", "price", "buy", "commercial"),
}


async def count_archive() -> None:
    """Counts every collection's scenes per product. A collection whose count
    fails keeps the number it had."""
    global _counted_at
    started = time.monotonic()
    gate = asyncio.Semaphore(_COUNT_AT_ONCE)

    async def one(c: names.Collection) -> bool:
        try:
            async with gate:
                data = await tools._stac("POST", "/aggregate", timeout=75, json={
                    "collections": [c.id],
                    "aggregations": ["platform_selection_datetime_frequency"],
                    "datetime_frequency_interval": "year",
                })
        except httpx.HTTPError:
            return False
        got = {a["name"]: a for a in data.get("aggregations") or []}
        # One product can sit under several platforms (CartoSat-2S's products
        # under each CartoSat-2 series satellite), so its counts add up.
        here: dict[tuple[str, str], int] = {}
        for platform in (got.get("platform_selection_datetime_frequency") or {}).get("buckets") or []:
            for product in platform.get("buckets") or []:
                key = (c.id, str(product["key"]))
                here[key] = here.get(key, 0) + int(product["frequency"])
        _counts.update(here)
        return True

    cat = await tools.catalogue()
    done = await asyncio.gather(*(one(c) for c in cat))
    _counted_at = time.time()
    log.info("counted the archive's scenes per product: %d of %d collections in %.0f s",
             sum(done), len(done), time.monotonic() - started)


async def keep_counted() -> None:
    """Counts the archive at start, then once a day."""
    while True:
        try:
            await count_archive()
        except Exception:  # noqa: BLE001 - a failed count is made again next time
            log.exception("counting the archive's scenes failed")
        await asyncio.sleep(RECOUNT_EVERY_S)


def _metres(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _access_wanted(word: str) -> str | None:
    w = word.lower()
    return next((access for access, words in _ACCESS_WORDS.items() if any(x in w for x in words)), None)


def _matches_product(words: str, p: dict[str, Any]) -> bool:
    """Whether every word the user gave for a product ("tiles", "L2A",
    "1x1 deg tiles", "GRD") is in the product's name or description."""
    held = " ".join(names.level_key(str(p.get(k) or "")) for k in ("product", "description", "selection"))
    keys = [names.level_key(w) for w in re.split(r"[\s,]+", words) if w.strip()]
    whole = names.level_key(words)
    return whole in held or all(k in held for k in keys if k)


def _dates(p: dict[str, Any]) -> str:
    first = p.get("catalogue_start") or p.get("start")
    last = p.get("catalogue_end") or p.get("end") or "today"
    return f"{first} to {last}" if first else ""


async def list_products(
    satellite: str | None = None,
    sensor: str | None = None,
    max_resolution_m: float | None = None,
    product: str | None = None,
    access: str | None = None,
) -> dict[str, Any]:
    """The products the archive offers, narrowed by any of the arguments."""
    cat = await tools.catalogue()
    listed = await query.archive_list(cat)
    pairs: set[tuple[str, str]] | None = None
    sats: set[str] | None = None
    if satellite or sensor:
        resolved = names.resolve(satellite, sensor, cat)
        if not resolved.unknown:
            pairs = {(c.satellite, c.sensor) for c in resolved.collections}
        else:
            # A satellite in the portal's list with no scenes in the catalogue.
            said = names.norm(satellite or "")
            sats = {str(s["satellite"]) for s in listed if said and names.norm(str(s["satellite"])).startswith(said)}
            if not sats or sensor:
                return tools._unknown_names(resolved, cat)
    wanted_access = _access_wanted(access) if access else None
    if access and wanted_access is None:
        return {"status": "invalid_request", "error": f"{access!r} is not an access; there are {', '.join(ACCESS)}."}

    rows: list[dict[str, Any]] = []
    for sat in listed:
        if sats is not None and sat["satellite"] not in sats:
            continue
        for p in sat["products"]:
            if pairs is not None and (sat["satellite"], p["sensor"]) not in pairs:
                continue
            metres = _metres(p.get("resolution_m"))
            if max_resolution_m is not None and (metres is None or metres > max_resolution_m):
                continue
            if product and not _matches_product(product, p):
                continue
            if wanted_access and sat.get("access") != wanted_access:
                continue
            scenes = _counts.get((p["collection"], p["selection"])) if p.get("collection") else None
            rows.append({
                "satellite": sat["satellite"],
                "sensor": p["sensor"],
                "product": p.get("product") or p.get("description") or None,
                "description": p.get("description") or None,
                "resolution_m": metres,
                "dates": _dates(p),
                "access": sat.get("access"),
                # In the explorer: its scenes can be counted and shown on the map.
                "in_explorer": bool(p.get("collection") and p.get("has_scenes")),
                "scenes": scenes,
            })
    rows.sort(key=lambda r: (r["resolution_m"] if r["resolution_m"] is not None else 1e9, r["satellite"], r["sensor"]))

    out: dict[str, Any] = {
        "status": "ok",
        "products": len(rows),
        "access_meaning": ACCESS,
        "scene_counts": (
            f"counted {time.strftime('%d %b %Y', time.localtime(_counted_at))} over the whole archive"
            if _counted_at else "still being counted; give no scene numbers"
        ),
    }
    narrowed = any(v is not None for v in (satellite, sensor, max_resolution_m, product, access))
    if len(rows) > _LIST_UP_TO and not narrowed:
        by_sat: dict[str, dict[str, Any]] = {}
        for r in rows:
            s = by_sat.setdefault(r["satellite"], {"satellite": r["satellite"], "sensors": [], "finest_m": None,
                                                   "products": 0, "scenes": 0, "access": r["access"]})
            if r["sensor"] not in s["sensors"]:
                s["sensors"].append(r["sensor"])
            if r["resolution_m"] is not None and (s["finest_m"] is None or r["resolution_m"] < s["finest_m"]):
                s["finest_m"] = r["resolution_m"]
            s["products"] += 1
            s["scenes"] += r["scenes"] or 0
        out["satellites"] = sorted(by_sat.values(), key=lambda s: s["satellite"])
        out["hint"] = ("Listed by satellite. Name a satellite, a sensor, a resolution or a product word to list "
                       "their products.")
    else:
        out["rows"] = rows
    same = [f"satellite {satellite!r}" if satellite else "no satellite",
            f"sensor {sensor!r}" if sensor else "no sensor"]
    if max_resolution_m is not None:
        same.append(f"max_resolution_m {max_resolution_m:g}")
    out["next"] = (
        "If the user's message also asks to filter, show or find scenes, call "
        f"show_scenes now, in this turn, with {', '.join(same)}, and the area and dates of the last search. "
        "Otherwise just answer."
    )
    return out
