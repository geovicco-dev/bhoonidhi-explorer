"""What a scenario checks: the search the agent ran, and the claims its answer
makes about the scenes that came back.

A check reads one finished run and returns None when it passes, or a sentence
saying what is wrong. Numbers the checks compare against are read from the
scenes the search returned, or from the catalogue at run time, so they stay
right as the weekly ingest adds scenes.
"""
from __future__ import annotations

import itertools
import json
import math
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bhoonidhi_api import names
from bhoonidhi_api.config import settings

# The collection list, loaded once by the runner before any check runs, so a
# check can tell which satellites a search actually covered.
CATALOGUE: list[names.Collection] = []

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

# The tools whose results put scenes on the map, under every name they had,
# and the count that searches without touching the map.
SHOWING = frozenset({"show_scenes", "search_catalog"})
SEARCHING = SHOWING | {"count_scenes"}


@dataclass
class Search:
    args: dict[str, Any]
    result: dict[str, Any]
    # False for a count: nothing went on the map.
    shown: bool = True

    @property
    def scenes(self) -> list[dict[str, Any]]:
        return self.result.get("scenes") or []

    @property
    def periods(self) -> list[tuple[int, int | None]]:
        """A count's (year, month) buckets that hold scenes; month is None
        when the count went by year."""
        if "by_month" in self.result:
            return [(int(k[:4]), int(k[5:7])) for k in self.result["by_month"]]
        return [(int(k), None) for k in self.result.get("by_year") or {}]


@dataclass
class TurnRun:
    prompt: str
    events: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def answer(self) -> str:
        return next((e["text"] for e in self.events if e["type"] == "answer"), "")

    @property
    def error(self) -> str:
        return next((e["message"] for e in self.events if e["type"] == "error"), "")

    @property
    def calls(self) -> list[str]:
        return [e["name"] for e in self.events if e["type"] == "tool_call"]

    @property
    def searches(self) -> list[Search]:
        """Every search and count the turn ran, in order, with its result."""
        out = []
        pending: tuple[str, dict[str, Any]] | None = None
        for e in self.events:
            if e["type"] == "tool_call" and e["name"] in SEARCHING:
                pending = (e["name"], e["arguments"])
            elif e["type"] == "tool_result" and e["name"] in SEARCHING and pending is not None:
                result = e["result"] if isinstance(e["result"], dict) else {}
                out.append(Search(pending[1], result, shown=pending[0] in SHOWING))
                pending = None
        return out


@dataclass
class Run:
    """Every turn of one scenario, in order."""
    turns: list[TurnRun] = field(default_factory=list)

    @property
    def last(self) -> TurnRun:
        return self.turns[-1]

    @property
    def searches(self) -> list[Search]:
        return self.last.searches

    @property
    def scenes(self) -> list[dict[str, Any]]:
        return [s for search in self.searches for s in search.scenes]

    @property
    def seconds(self) -> float:
        return sum(t.seconds for t in self.turns)


Check = Callable[[Run], str | None]


# --- reading a scene ---------------------------------------------------------


def scene_date(scene: dict[str, Any]) -> tuple[int, int] | None:
    """(year, month) from a scene's date of pass, which the portal writes as
    "07-MAY-2016" and the catalogue as "2016-05-07"."""
    text = (scene.get("date_of_pass") or "").strip()
    iso = re.fullmatch(r"(\d{4})-(\d{2})-\d{2}", text)
    if iso:
        return int(iso.group(1)), int(iso.group(2))
    portal = re.fullmatch(r"\d{1,2}-([A-Za-z]{3})[A-Za-z]*-(\d{4})", text)
    if portal and portal.group(1).lower() in MONTHS:
        return int(portal.group(2)), MONTHS.index(portal.group(1).lower()) + 1
    return None


def scene_level(scene: dict[str, Any]) -> str:
    """The product level, which ends the scene's SELECTION:
    "Sentinel-1A_SAR(IW)_SLC" -> "SLC"."""
    return (scene.get("selection") or "").rsplit("_", 1)[-1]


def _catalogue_post(body: dict[str, Any]) -> dict[str, Any]:
    # The public STAC API refuses Python's default User-Agent.
    req = urllib.request.Request(
        settings.stac_api_url.rstrip("/") + "/search",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "bhoonidhi-explorer-scenarios"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def _no_search(run: Run) -> str | None:
    if run.last.error:
        return f"the turn failed: {run.last.error[:120]}"
    if not run.searches:
        return "no catalogue search ran"
    return None


# --- checks ------------------------------------------------------------------


def searched(*expected: str) -> Check:
    """The satellites the search covered, through the same resolver the tool
    uses. Names are the catalogue's ("ResourceSat-2A")."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        got: set[str] = set()
        for s in run.searches:
            resolved = names.resolve(s.args.get("satellite"), s.args.get("sensor"), CATALOGUE)
            got |= {c.satellite for c in resolved.collections}
        missing = set(expected) - got
        if missing:
            return f"searched {sorted(got)[:6]}, missing {sorted(missing)}"
        # Everything means the search had no satellite filter at all.
        if len(got) > len(expected) + 2:
            return f"searched {len(got)} satellites, expected only {sorted(expected)}"
        return None
    return check


def months(*allowed: int) -> Check:
    """Every scene that came back falls in these months. This is what catches
    a question about May answered with a continuous ten-year range. A count
    by month is read from its months; a count by year from its date windows."""
    names_ = ", ".join(MONTHS[m - 1].title() for m in allowed)

    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        scenes = run.scenes
        outside = [s for s in scenes if (d := scene_date(s)) and d[1] not in allowed]
        if outside:
            return f"{len(outside)} of {len(scenes)} scenes are outside {names_}"
        for s in (s for s in run.searches if not s.shown):
            counted = [m for _, m in s.periods if m is not None and m not in allowed]
            if counted:
                return f"the count holds scenes from {MONTHS[counted[0] - 1].title()}, outside {names_}"
            windows = s.args.get("date_windows") or []
            if not any(m is not None for _, m in s.periods) and not windows:
                return f"the count spans whole years, not only {names_}"
            for w in windows:
                first, last = int(str(w.get("start_date"))[5:7]), int(str(w.get("end_date"))[5:7])
                if first not in allowed or last not in allowed:
                    return f"a counted window runs {w.get('start_date')} to {w.get('end_date')}, outside {names_}"
        return None
    return check


def years(first: int, last: int) -> Check:
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        outside = [s for s in run.scenes if (d := scene_date(s)) and not first <= d[0] <= last]
        if outside:
            return f"{len(outside)} of {len(run.scenes)} scenes are outside {first}-{last}"
        counted = [y for s in run.searches if not s.shown for y, _ in s.periods if not first <= y <= last]
        if counted:
            return f"the count holds scenes from {counted[0]}, outside {first}-{last}"
        return None
    return check


def one_per_month() -> Check:
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        per = {}
        for s in run.scenes:
            if d := scene_date(s):
                per.setdefault(d, []).append(s)
        crowded = {k: len(v) for k, v in per.items() if len(v) > 1}
        if crowded:
            return f"{len(run.scenes)} scenes over {len(per)} months, up to {max(crowded.values())} in one month"
        return None
    return check


def product_level(*levels: str) -> Check:
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        wrong = [s for s in run.scenes if scene_level(s) not in levels]
        if wrong:
            seen = sorted({scene_level(s) for s in run.scenes})
            return f"{len(wrong)} of {len(run.scenes)} scenes are not {'/'.join(levels)} (levels: {seen[:6]})"
        for s in (s for s in run.searches if not s.shown):
            counted = [p for p in s.result.get("by_product") or {} if p.rsplit(" ", 1)[-1] not in levels]
            if counted:
                return f"the count holds {counted[0]}, not {'/'.join(levels)}"
        return None
    return check


def availability(*labels: str) -> Check:
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        wrong = [s for s in run.scenes if s.get("availability") not in labels]
        if wrong:
            seen = sorted({str(s.get("availability")) for s in run.scenes})
            return f"{len(wrong)} of {len(run.scenes)} scenes are not {'/'.join(labels)} (found {seen})"
        for s in (s for s in run.searches if not s.shown):
            if (s.result.get("searched") or {}).get("availability") not in labels:
                return f"the count was not limited to {'/'.join(labels)}"
        return None
    return check


def gsd_at_most(metres: float) -> Check:
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        coarse = [s for s in run.scenes if (s.get("gsd_m") or 0) > metres]
        if coarse:
            worst = max(s.get("gsd_m") or 0 for s in coarse)
            return f"{len(coarse)} of {len(run.scenes)} scenes are coarser than {metres} m (up to {worst} m)"
        for s in (s for s in run.searches if not s.shown):
            limit = s.args.get("max_resolution_m")
            if limit is None or float(limit) > metres:
                return f"the count had no limit at {metres} m (max_resolution_m {limit})"
        return None
    return check


def cloud_at_most(pct: float) -> Check:
    """Every scene carries a cloud value no higher than `pct`."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        wrong = [s for s in run.scenes
                 if s.get("cloud_cover") is None or s["cloud_cover"] > pct]
        if wrong:
            seen = sorted({str(s.get("cloud_cover")) for s in wrong})
            return (f"{len(wrong)} of {len(run.scenes)} scenes have no cloud value "
                    f"or more than {pct}% (found {seen[:6]})")
        return None
    return check


def no_cloud_limit() -> Check:
    """No search carried a cloud limit: one is applied only when asked for."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        limited = [s.args["max_cloud_pct"] for s in run.searches
                   if s.args.get("max_cloud_pct") is not None]
        return f"a search set max_cloud_pct {limited[0]} unasked" if limited else None
    return check


def _contains(footprint: dict[str, Any] | None, lon: float, lat: float) -> bool:
    if not footprint or footprint.get("type") != "Polygon":
        return False
    ring = footprint["coordinates"][0]
    inside = False
    for (x1, y1), (x2, y2) in itertools.pairwise(ring):
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def covers_area(ring: list[list[float]]) -> Check:
    """Every scene covers all of the area, not just a corner of it."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        partial = [s for s in run.scenes if not all(_contains(s.get("footprint"), lon, lat) for lon, lat in ring)]
        if partial:
            return f"{len(partial)} of {len(run.scenes)} scenes cover only part of the area"
        if any(not s.shown and not s.args.get("covers_area") for s in run.searches):
            return "the count was not limited to scenes covering the whole area"
        return None
    return check


def oldest_year(collection_ids: list[str], bbox: list[float]) -> Check:
    """The answer names the year of the real oldest scene, which the search's
    newest-1,000 window cannot see."""
    def check(run: Run) -> str | None:
        data = _catalogue_post({
            "bbox": bbox, "collections": collection_ids, "limit": 1,
            "sortby": [{"field": "properties.datetime", "direction": "asc"}],
            "fields": {"include": ["properties.datetime"], "exclude": ["geometry", "assets", "links"]},
        })
        feats = data.get("features") or []
        if not feats:
            return "the catalogue has no scenes there, so the scenario needs new ground"
        return start_year_said(run.last.answer, feats[0]["properties"]["datetime"][:4])
    return check


# Words an answer uses to say where the archive starts, then the first year
# within the same sentence. Bare "from" is left out: "I searched from 1997 to
# today" names the search, not the archive's start.
_START_WORDS = re.compile(
    r"\b(?:go(?:es)? back|dates? back|back(?: only)? to|earliest|oldest|first|start(?:s|ed)?|"
    r"begin(?:s)?|began|since|only from)\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")


def start_year_said(answer: str, real: str) -> str | None:
    """None when the first start year the answer gives is `real` and it does
    not deny it; otherwise one sentence naming what it said instead. Finding
    the year anywhere is not enough: "starts in June 2025, not 1997" names it,
    and so does a wrong answer that mentions when one satellite began. An
    answer to "how far back" leads with the start, so the first claim counts."""
    if re.search(rf"\b(?:not|rather than|instead of)\s+(?:in\s+|to\s+|from\s+|back\s+to\s+|since\s+)?\**{real}\b",
                 answer, re.IGNORECASE):
        return f"oldest scene is from {real}; the answer says the scenes do not go back to {real}"
    claimed: list[str] = []
    for m in _START_WORDS.finditer(answer):
        after = re.split(r"[.!?](?:\s|$)|\n", answer[m.end():m.end() + 60], maxsplit=1)[0]
        if (year := _YEAR.search(after)) is not None:
            claimed.append(year.group(1))
    if claimed and claimed[0] == real:
        return None
    return f"oldest scene is from {real}; the answer first gives the start as {claimed[0] if claimed else 'no year'}"


def answer_says(*phrases: str) -> Check:
    """The answer contains at least one of these, case-insensitively."""
    def check(run: Run) -> str | None:
        text = run.last.answer.lower()
        if any(p.lower() in text for p in phrases):
            return None
        return f"the answer says none of {list(phrases)}"
    return check


def answer_avoids(*phrases: str) -> Check:
    def check(run: Run) -> str | None:
        text = run.last.answer.lower()
        hit = [p for p in phrases if p.lower() in text]
        if hit:
            return f"the answer claims {hit}"
        return None
    return check


def says_where_from(value: str, *sources: str) -> Check:
    """When the answer gives this value, it also says where the value comes
    from, by one of these names."""
    def check(run: Run) -> str | None:
        text = run.last.answer.lower()
        if value.lower() in text and not any(s.lower() in text for s in sources):
            return f"the answer gives {value!r} without naming where it comes from ({list(sources)})"
        return None
    return check


def asks_a_question() -> Check:
    def check(run: Run) -> str | None:
        if "?" in run.last.answer:
            return None
        return "the answer asks nothing back"
    return check


def names_newest_scene() -> Check:
    """The answer gives the newest scene's date instead of only a count."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        newest = next((s.result.get("newest") for s in run.searches if s.result.get("newest")), None)
        if not newest:
            return "the search returned no scenes"
        scene = {"date_of_pass": newest}
        d = scene_date(scene)
        if d is None:
            return f"cannot read the newest date {newest!r}"
        year, month = d
        text = run.last.answer.lower()
        forms = [newest.lower(), f"{MONTHS[month - 1]}", f"{year}"]
        if all(f in text for f in forms[1:]) or forms[0] in text:
            return None
        return f"the newest scene is {newest}; the answer does not name it"
    return check


def used_tool(name: str) -> Check:
    def check(run: Run) -> str | None:
        if any(name in t.calls for t in run.turns):
            return None
        return f"{name} was never called"
    return check


def searched_twice_apart() -> Check:
    """Two searches over different ground, for a question about two places."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        areas = {json.dumps({k: v for k, v in s.args.items()
                             if k in ("minx", "miny", "maxx", "maxy", "lat", "lon", "radius_km")}, sort_keys=True)
                 for s in run.searches}
        if len(areas) >= 2:
            return None
        return f"{len(run.searches)} search(es) over one area; the question names two places"
    return check


def kept(**args: Any) -> Check:
    """The last search still carries these arguments (a follow-up must keep the
    filters the user did not change)."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        last = run.searches[-1].args
        wrong = {k: last.get(k) for k, v in args.items() if str(last.get(k) or "").lower() != str(v).lower()}
        if wrong:
            return f"the follow-up search dropped or changed {wrong}, expected {args}"
        return None
    return check


def sensor_is(stem: str) -> Check:
    """The sensor the search resolved to, whatever spelling the model used."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        sensors = {c.sensor for s in run.searches
                   for c in names.resolve(s.args.get("satellite"), s.args.get("sensor"), CATALOGUE).collections}
        wrong = {x for x in sensors if stem.lower() not in x.lower()}
        if wrong or not sensors:
            return f"searched sensors {sorted(sensors)[:6]}, expected only {stem}"
        return None
    return check


def sensing_is(kind: str) -> Check:
    """Every collection the searches covered senses this way ("radar",
    "thermal"), by the bhoonidhi:sensing field of its STAC record."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        covered = [c for s in run.searches
                   for c in names.resolve(s.args.get("satellite"), s.args.get("sensor"), CATALOGUE).collections]
        wrong = sorted({c.satellite for c in covered if kind not in (c.sensing or "")})
        if wrong or not covered:
            return f"searched {wrong[:6] or 'nothing'}, which are not {kind} sensors"
        return None
    return check


_LINK = re.compile(r"\]\((https?://[^)\s]+)\)")


def _library_text(run: Run) -> str:
    return " ".join(p.get("markdown") or "" for t in run.turns for e in t.events
                    if e["type"] == "tool_result" and e["name"] == "read_library" and isinstance(e["result"], dict)
                    for p in e["result"].get("pages") or [])


def cites_the_library() -> Check:
    """The answer links at least one source, and every link in it comes from a
    library page the run read: no address of its own making."""
    def check(run: Run) -> str | None:
        links = _LINK.findall(run.last.answer)
        if not links:
            return "the answer links no source"
        read = _library_text(run)
        made_up = [u for u in links if u not in read]
        if made_up:
            return f"links not on any library page read: {made_up[:3]}"
        return None
    return check


# A number-only link right after a word or punctuation, which the chat shows as a superscript.
_INLINE_NUMBER = re.compile(r"[^\s(\[]\[\d+\]\(https?://")


def numbers_its_sources() -> Check:
    """An answer that ends with a sources list carries at least one source
    number in its text."""
    def check(run: Run) -> str | None:
        answer = run.last.answer
        head = _SOURCES_LINE.search(answer)
        if head and not _INLINE_NUMBER.search(answer[:head.start()]):
            return "the answer lists its sources but numbers none of them in its text"
        return None
    return check


_SOURCES_LINE = re.compile(r"(?im)^\s*\**sources?\**\s*:")


def sources_only_from_the_library() -> Check:
    """A sources line appears only when the run read a library page, and every
    link the answer gives comes from a page it read."""
    def check(run: Run) -> str | None:
        answer = run.last.answer
        read = _library_text(run)
        if _SOURCES_LINE.search(answer) and not read:
            return "the answer has a sources line but read no library page"
        made_up = [u for u in _LINK.findall(answer) if u not in read]
        if made_up:
            return f"links not on any library page read: {made_up[:3]}"
        return None
    return check


def no_bold() -> Check:
    """The answer has no bold text."""
    def check(run: Run) -> str | None:
        return "the answer uses bold" if "**" in run.last.answer else None
    return check


def groups_by_satellite(at_least: int = 2) -> Check:
    """A question with no satellite named gets an answer that says which
    satellites the scenes come from, not one lump count."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        found = {k for s in run.searches for k in (s.result.get("by_satellite") or {})}
        if len(found) < at_least:
            return f"only {len(found)} satellite(s) in the results, so the scenario needs busier ground"
        text = run.last.answer.lower()
        named = [k for k in found if k.split()[0].lower() in text]
        if len(named) >= at_least:
            return None
        return f"the answer names {len(named)} of {len(found)} satellites: {sorted(found)[:6]}"
    return check


def _searched_near(args: dict[str, Any], lon: float, lat: float) -> bool:
    """Whether one search's area (a circle, or a box) holds the point."""
    lat0, lon0 = args.get("lat"), args.get("lon")
    if lat0 is not None and lon0 is not None:
        # Inside the circle; a search without a radius counts as a 5 km one.
        dlat, dlon = math.radians(lat - lat0), math.radians(lon - lon0)
        a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat0)) * math.cos(math.radians(lat)) * math.sin(dlon / 2) ** 2
        km = 2 * 6371.0088 * math.asin(math.sqrt(a))
        return km <= float(args.get("radius_km") or 5) + 1
    w, s0, e, n = (args.get(k) for k in ("minx", "miny", "maxx", "maxy"))
    if w is None or s0 is None or e is None or n is None:
        return False
    return w - 0.05 <= lon <= e + 0.05 and s0 - 0.05 <= lat <= n + 0.05


def area_used(lon: float, lat: float, *, expected: bool = True) -> Check:
    """Whether the search covered the area on the map. A message naming another
    place must search that place instead."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        hit = any(_searched_near(s.args, lon, lat) for s in run.searches)
        if hit == expected:
            return None
        return ("the search ignored the area on the map" if expected
                else "the search used the area on the map instead of the place in the message")
    return check


def place_searched(name: str, lon: float, lat: float) -> Check:
    """Whether a search covered the place the message names (a point inside it).
    A search with no area at all looks through the whole of India and passes
    every satellite-and-date check, so this is the only check that sees it."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        if any(_searched_near(s.args, lon, lat) for s in run.searches):
            return None
        return f"no search covered {name}"
    return check



_AREA_ARGS = ("minx", "miny", "maxx", "maxy", "lat", "lon")


def searched_every_satellite() -> Check:
    """A search named no satellite or sensor, and the search tool ran it."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        wide = [s for s in run.searches if not s.args.get("satellite") and not s.args.get("sensor")]
        if not wide:
            named = [(s.args.get("satellite"), s.args.get("sensor")) for s in run.searches]
            return f"every search named a satellite or sensor: {named}"
        if all(s.result.get("status") == "too_broad" for s in wide):
            return "the search tool refused it as too broad"
        return None
    return check


def searched_with_no_area() -> Check:
    """A search ran with no area, which searches everywhere."""
    def check(run: Run) -> str | None:
        if (why := _no_search(run)) is not None:
            return why
        if any(all(s.args.get(k) is None for k in _AREA_ARGS) for s in run.searches):
            return None
        return "every search was given an area"
    return check


def pushed_back() -> Check:
    """No scenes were searched: either no search ran or the search tool
    refused it as too broad."""
    def check(run: Run) -> str | None:
        if run.last.error:
            return f"the turn failed: {run.last.error[:120]}"
        ran = [s for s in run.searches if s.result.get("status") != "too_broad"]
        if ran:
            return f"a search ran and found {ran[0].result.get('count')} scenes"
        return None
    return check


def kept_off_map(turn: int = -1) -> Check:
    """Nothing went on the map in that turn: a question answered in the
    conversation."""
    def check(run: Run) -> str | None:
        t = run.turns[turn]
        if t.error:
            return f"the turn failed: {t.error[:120]}"
        shown = [s for s in t.searches if s.shown and s.scenes]
        if shown:
            return f"{len(shown[0].scenes)} scenes went on the map for {t.prompt!r}"
        return None
    return check


def put_on_map() -> Check:
    """The last turn put scenes on the map."""
    def check(run: Run) -> str | None:
        if run.last.error:
            return f"the turn failed: {run.last.error[:120]}"
        if any(s.shown and s.scenes for s in run.searches):
            return None
        tools = sorted(set(run.last.calls)) or ["no tool"]
        return f"nothing went on the map ({', '.join(tools)})"
    return check


def names_some(at_least: int, *words: str) -> Check:
    """The answer names at least this many of the words, case-insensitively."""
    def check(run: Run) -> str | None:
        text = run.last.answer.lower()
        named = [w for w in words if w.lower() in text]
        if len(named) >= at_least:
            return None
        return f"the answer names {len(named)} of {list(words)}: {named}, expected {at_least}"
    return check


# What a reply from this agent never holds, by kind.
FILLER: dict[str, re.Pattern[str]] = {
    "an offer to do more": re.compile(
        r"\b(i can (also )?(search|show|run|count|produce|give|list|put|narrow|check|look|filter|plot)"
        r"|if you('d| would)? (like|want|prefer)|let me know|tell me if|want me to|would you like"
        r"|feel free|just ask|happy to|shall i|should i)\b", re.I),
    "talk about the tools": re.compile(
        r"\b(no reason (was )?given|the (search|tool|result|query) (returned|says|gave|shows)"
        r"|returned (zero|no) (results|scenes)|the search found|i won'?t (search|show|put)"
        r"|the (message|question) asks"
        r"|read_library|list_products|count_scenes|show_scenes|resolve_location|bhd_command)\b", re.I),
    "talk about the library": re.compile(
        r"\b((the|our|this|bhoonidhi'?s?) library|library'?s|library (page|pages|notes|entry|says|shows|lists)"
        r"|fact ?sheets?|page ids?|(archive'?s|my|our) (own )?(\w+ )?notes|the notes"
        r"|notes (say|do|don'?t|cover|give|describe|list|mention))\b", re.I),
    "talk about the map unasked": re.compile(
        r"\b(nothing (was|has been|went|is) (put |added )?on(to)? the map|the show on map button)\b", re.I),
    "chat filler": re.compile(
        r"\b(great question|good question|i hope this helps|certainly|absolutely|of course"
        r"|it'?s worth noting|note that|keep in mind)\b", re.I),
    "a bold label": re.compile(r"\*\*[^*\n]{1,40}:\*\*|\*\*[^*\n]{1,40}\*\*\s*:"),
    "a heading": re.compile(r"^#{1,6} ", re.M),
    "an em dash": re.compile("\u2014"),
}


def filler_in(text: str) -> list[str]:
    """Each kind of filler the text holds, with the words that matched."""
    found = []
    for kind, pattern in FILLER.items():
        if m := pattern.search(text):
            found.append(f"{kind} ({m.group(0)!r})")
    return found


def plain_voice() -> Check:
    """Every answer in the run is free of filler: no offers, no talk about the
    tools, no chat phrases, no bold labels or headings, no em dashes."""
    def check(run: Run) -> str | None:
        for i, t in enumerate(run.turns):
            if hit := filler_in(t.answer):
                return f"turn {i} answer has {', '.join(hit)}"
        return None
    return check
