"""The remote sensing library the STAC API publishes at /library: pages on
concepts (what radar is, bands, resolution, product levels), on uses (floods,
crops), on data the archive does not hold and on the tools around the STAC
API, and one fact sheet per sensor. The agent reads them with read_library.

The index and every page are read once, in the background at start, and kept
for the life of the process, so no answer waits on them; a page not read yet
is fetched when asked for.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

from . import names, tools

log = logging.getLogger("bhoonidhi_api")

_index: list[dict[str, Any]] | None = None
_pages: dict[str, dict[str, Any]] = {}
_reading = asyncio.Lock()

# Pages read at once while loading.
_READ_AT_ONCE = 4
# Fact sheets returned for one name at most ("Sentinel" names two).
_SHEETS_UP_TO = 3
# Pages named for one search at most: the first is read, the others listed.
_NEAR_UP_TO = 3


def _path(entry: dict[str, Any]) -> str:
    return f"/library/sensors/{entry['id']}" if entry.get("kind") == "sensor" else f"/library/{entry['id']}"


async def _page(entry: dict[str, Any]) -> dict[str, Any] | None:
    key = _path(entry)
    if key not in _pages:
        try:
            _pages[key] = await tools._stac("GET", key, timeout=20)
        except httpx.HTTPError as exc:
            log.warning("library page %s could not be read: %s", key, exc)
            return None
    return _pages[key]


async def _read_index() -> bool:
    """Reads the index unless it is read already; False when it cannot be."""
    global _index
    async with _reading:
        if _index is None:
            try:
                data = await tools._stac("GET", "/library", timeout=20)
            except httpx.HTTPError as exc:
                log.warning("the STAC API's library could not be read: %s", exc)
                return False
            _index = list(data.get("pages") or [])
    return True


async def load() -> None:
    """Reads the index and every page. A failed read leaves the index empty,
    and the next question reads it again."""
    if not await _read_index():
        return
    gate = asyncio.Semaphore(_READ_AT_ONCE)

    async def one(entry: dict[str, Any]) -> None:
        async with gate:
            await _page(entry)

    await asyncio.gather(*(one(e) for e in _index or []))
    log.info("read the library: %d pages", len(_pages))


def topics() -> list[dict[str, Any]]:
    """The pages that are not sensor fact sheets, as id, kind and title; empty
    until the index is read."""
    return [
        {"id": e["id"], "kind": e["kind"], "title": e["title"]}
        for e in _index or []
        if e.get("kind") != "sensor"
    ]


def sheet_summary(sheet_id: str) -> str | None:
    """A sensor fact sheet's one-sentence summary, from the index read at
    start; None before it is read or for a page that is not a fact sheet."""
    entry = next((e for e in _index or [] if e["id"] == sheet_id and e.get("kind") == "sensor"), None)
    return (entry or {}).get("summary") or None


def sources() -> dict[str, str]:
    """Every source the pages read so far cite, by address, as a line of a
    sources list: "[title](address), publisher"."""
    return {
        s["url"]: f"[{s['title']}]({s['url']}), {s['publisher']}"
        for page in _pages.values() for s in page.get("sources") or [] if s.get("url")
    }


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 2}


# Words too common in page summaries to pick a page by.
_COMMON = {"the", "and", "for", "what", "how", "which", "with", "from", "are", "data", "its", "not", "this",
           "that", "does", "where", "when", "why", "can", "into", "about", "archive"}


# A topic page's pointer to a sensor's fact sheet, "(fact sheet `library/sensors/msi`)".
_SHEET_REF = re.compile(r"\(fact sheet `library/sensors/([^`]+)`\)")


def _slim(page: dict[str, Any]) -> dict[str, Any]:
    """A page as the model reads it, with each fact sheet pointer given as
    the read_library id to look it up by."""
    out = {k: page.get(k) for k in ("id", "kind", "title", "markdown")}
    if out["markdown"]:
        out["markdown"] = _SHEET_REF.sub(r"[read_library: \1]", out["markdown"])
    return out


async def read_library(page: str) -> dict[str, Any]:
    """A library page by its id, or the fact sheets of the satellites or
    sensors a name selects, or the pages whose titles share its words, or
    else whose summaries do; a page found carries how to answer from it."""
    out = await _find(page)
    if out.get("status") == "ok":
        out["how_to_answer"] = _HOW_TO_ANSWER
    return out


_HOW_TO_ANSWER = (
    "Give what these pages say as plain facts. End every sentence that states a fact with the number of its "
    "source in square brackets, such as 'Sentinel-1 carries a C-band radar [1].', and end the answer with "
    "'Sources:' and a numbered list of the links you relied on, in that order, such as '1. [ESA](address)'. "
    "A fact from the archive's own listing takes no number. "
    "Name the publisher (ESA, NASA, NRSC, KARI) or say 'the published sources'. The user never sees these "
    "pages, so never mention them under any name. If they do not answer the question, say you don't have "
    "that and point to the sources to check."
)


async def _find(page: str) -> dict[str, Any]:
    if not await _read_index() or _index is None:
        return {"status": "unavailable", "error": "The library could not be read from the STAC API just now."}
    wanted = page.strip()
    by_id = {e["id"]: e for e in _index}
    said = _words(wanted)
    topics = [e for e in _index if e.get("kind") != "sensor"]

    def near(entries: list[dict[str, Any]], text_of: Callable[[dict[str, Any]], str],
             words: set[str] = said) -> list[dict[str, Any]]:
        scored = sorted(((len(words & _words(text_of(e))), e) for e in entries), key=lambda pair: -pair[0])
        return [e for score, e in scored if score][:_NEAR_UP_TO]

    async def first_of(found: list[dict[str, Any]]) -> dict[str, Any]:
        got = await _page(found[0])
        out: dict[str, Any] = {"status": "ok", "pages": [_slim(got)]} if got else {"status": "unavailable"}
        if len(found) > 1:
            out["also"] = [{"id": e["id"], "title": e["title"]} for e in found[1:]]
        return out

    def titled(e: dict[str, Any]) -> str:
        return f"{e['id']} {e['title']}"

    if wanted in by_id:
        return await first_of([by_id[wanted]])
    if pages := near(topics, titled):
        return await first_of(pages)

    cat = await tools.catalogue()
    resolved = names.resolve(wanted, None, cat)
    if resolved.unknown:
        resolved = names.resolve(None, wanted, cat)
    sheets: list[str] = []
    if not resolved.unknown:
        named = dict.fromkeys(c.facts.get("library") for c in resolved.collections)
        sheets = [s for s in named if s and s in by_id]
    if sheets:
        got = [await _page(by_id[s]) for s in sheets[:_SHEETS_UP_TO]]
        out: dict[str, Any] = {"status": "ok", "pages": [_slim(g) for g in got if g]}
        if len(sheets) > _SHEETS_UP_TO:
            out["more_sheets"] = sheets[_SHEETS_UP_TO:]
        return out

    if sheets_near := near([e for e in _index if e.get("kind") == "sensor"], titled):
        return await first_of(sheets_near)
    if summary_near := near(topics, lambda e: e.get("summary") or "", said - _COMMON):
        return await first_of(summary_near)
    return {
        "status": "not_found",
        "error": f"No library page for {wanted!r}.",
        "pages": [{"id": e["id"], "title": e["title"]} for e in topics],
    }
