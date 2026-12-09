"""Tool-layer tests against a fake catalogue: search shaping, circles, counts,
names, the model's summary, and the hand-off commands."""
from __future__ import annotations

import asyncio
import json
import math
import re
import shlex
import sys
import time
from datetime import date

import httpx
import pytest

from bhoonidhi_api import agent, tools
from bhoonidhi_api.config import settings


def _collection(cid, platform, instrument, gsd, start):
    return {
        "id": cid,
        "summaries": {"platform": [platform], "instruments": [instrument], "gsd": [gsd]},
        "extent": {"temporal": {"interval": [[f"{start}T00:00:00Z", None]]}},
    }


COLLECTIONS = {
    "collections": [
        _collection("sentinel-2b-msi", "sentinel-2b", "MSI", 10.0, "2017-03-07"),
        _collection("resourcesat-2-liss4-mx23", "resourcesat-2", "LISS4(MX23)", 5.8, "2011-04-20"),
        _collection("resourcesat-2a-liss4-mx23", "resourcesat-2a", "LISS4(MX23)", 5.8, "2016-12-07"),
        # No items yet: borrows its sibling's name.
        _collection("resourcesat-2a-awifs", "resourcesat-2a", "AWIFS", 56.0, "2016-12-07"),
        # A satellite no longer flying: offered like any other.
        _collection("sentinel-1b-sar-iw", "sentinel-1b", "SAR(IW)", 10.0, "2016-04-25"),
    ]
}
# What each collection's items carry in SELECTION. One collection can hold
# several product levels, and each family spells them its own way.
SELECTIONS = {
    "sentinel-2b-msi": ["Sentinel-2B_MSI_Level-1C", "Sentinel-2B_MSI_Level-2A"],
    "resourcesat-2-liss4-mx23": ["ResourceSat-2_LISS4(MX23)_L2"],
    "resourcesat-2a-liss4-mx23": ["ResourceSat-2A_LISS4(MX23)_L2"],
    "sentinel-1b-sar-iw": ["Sentinel-1B_SAR(IW)_GRD"],
}

ITEM = {
    "type": "Feature",
    "id": "SEN2B_MSI_x",
    "collection": "sentinel-2b-msi",
    "geometry": {"type": "Polygon", "coordinates": [[[91, 26], [92, 26], [92, 25], [91, 25], [91, 26]]]},
    "properties": {
        "SATELLITE": "SEN2B", "SENSOR": "MSI", "SELECTION": "Sentinel-2B_MSI_Level-2A",
        "DOP": "2024-01-01", "datetime": "2024-01-01T00:00:00Z", "gsd": 10.0,
        "bhoonidhi:availability": "direct_unavailable", "bhoonidhi:downloadable": True,
    },
    "assets": {"thumbnail": {"href": "https://bhoonidhi.nrsc.gov.in/q/x.jpg"}},
}

# Collections whose queryables list a cloud value, and the date of their
# oldest scene that has one.
CLOUD_COLLECTIONS = {"sentinel-2b-msi"}
CLOUD_FROM = "2024-06-01T05:00:00Z"
ESA_RECORD = {
    "rel": "via", "type": "application/geo+json", "title": "ESA record of this scene (Copernicus Data Space)",
    "href": "https://stac.dataspace.copernicus.eu/v1/collections/sentinel-2-l2a/items/S2B_x",
}
CLOUDY_ITEM = {
    **ITEM,
    "properties": {**ITEM["properties"], tools.CLOUD_COVER: 7.4},
    "links": [{"rel": "self", "href": "http://stac.test/x"}, ESA_RECORD],
}


class Seen(list):
    """The search bodies a fake catalogue received; `counts` holds the
    /aggregate requests a capped search adds, kept apart so tests of the
    main search still read it at [0], and `availability` the availability
    values the whole result was counted for."""

    counts: list[dict]
    availability: list[str]


# The fake /aggregate's answer for a capped search: every match counted.
COUNTED = {"aggregations": [
    {"name": "total_count", "value": 5432},
    {"name": "datetime_min", "value": "1997-01-03T00:00:00Z"},
    {"name": "collection_frequency", "buckets": [{"key": "sentinel-2b-msi", "frequency": 5432}]},
]}


def _fake(monkeypatch, features=None, more=False, count_status=200, availability_counts=None, availability_status=200):
    """A fake catalogue. Returns the search bodies it received (the level
    sampling done while loading the collections is left out).
    availability_counts gives the whole result's count per availability value."""
    seen = Seen()
    seen.counts = []
    seen.availability = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/collections":
            assert request.url.params.get("limit") == "1000"
            return httpx.Response(200, json=COLLECTIONS)
        if request.url.path == "/aggregate":
            body = json.loads(request.content)
            if body["aggregations"] == ["total_count"]:
                clause = body["filter"] if body["filter"]["op"] == "=" else body["filter"]["args"][-1]
                value = clause["args"][1]
                seen.availability.append(value)
                if availability_status != 200:
                    return httpx.Response(availability_status, json={"detail": "failed"})
                n = (availability_counts or {}).get(value, 0)
                return httpx.Response(200, json={"aggregations": [{"name": "total_count", "value": n}]})
            seen.counts.append(body)
            return httpx.Response(count_status, json=COUNTED if count_status == 200 else {"detail": "too long"})
        if request.url.path == "/queryables":
            # The STAC API's own queryables list a field any collection has.
            props = {"gsd": {"type": "number"}}
            if CLOUD_COLLECTIONS:
                props[tools.CLOUD_COVER] = {"type": "number"}
            return httpx.Response(200, json={"properties": props})
        if request.url.path.endswith("/queryables"):
            cid = request.url.path.split("/")[2]
            props = {"gsd": {"type": "number"}}
            if cid in CLOUD_COLLECTIONS:
                props[tools.CLOUD_COVER] = {"type": "number"}
            return httpx.Response(200, json={"properties": props})
        if request.url.path == "/search":
            body = json.loads(request.content)
            # Loading the catalogue asks each collection for its SELECTION
            # values only; a real search asks for the full item fields.
            if body.get("fields", {}).get("exclude") == ["geometry", "assets", "links"]:
                # The oldest scene with a cloud value.
                if (body.get("filter") or {}).get("op") == ">=":
                    return httpx.Response(200, json={"features": [{"properties": {"datetime": CLOUD_FROM}}]})
                sels = SELECTIONS.get(body["collections"][0], [])
                # A lookup of one SELECTION value finds it only if the items carry it.
                if (body.get("filter") or {}).get("op") == "=":
                    sels = [s for s in sels if s == body["filter"]["args"][1]]
                return httpx.Response(200, json={"features": [{"properties": {"SELECTION": s}} for s in sels]})
            seen.append(body)
            links = [{"rel": "next", "href": "x"}] if more else []
            return httpx.Response(200, json={"features": [ITEM] if features is None else features, "links": links})
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    monkeypatch.setattr(tools, "_catalogue_cache", None)
    monkeypatch.setattr(tools, "_cloud_cache", {})
    monkeypatch.setattr(tools, "_cloud_from_cache", {})
    monkeypatch.setattr(tools, "_cloud_recorded_cache", None)
    monkeypatch.setattr(tools.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    return seen


@pytest.fixture
def fake_stac(monkeypatch):
    return _fake(monkeypatch)


@pytest.fixture
def fake_stac_empty(monkeypatch):
    """A catalogue that finds nothing, for the reasons an empty result gives.
    Sentinel-2B here ends in 2019, standing in for Sentinel-1B's 2021."""
    monkeypatch.setitem(COLLECTIONS, "collections", [
        {**c, "extent": {"temporal": {"interval": [["2017-03-07T00:00:00Z", "2019-12-31T00:00:00Z"]]}}}
        if c["id"] == "sentinel-2b-msi" else c
        for c in COLLECTIONS["collections"]
    ])
    return _fake(monkeypatch, features=[])


@pytest.fixture(autouse=True)
def no_archive_cache(monkeypatch):
    """The tests describe a catalogue of their own, so the developer's real
    `bhd` cache must not feed product levels into them."""
    monkeypatch.setattr(tools.archive, "selections", lambda *a, **k: {})
    monkeypatch.setattr(tools.archive, "satellites", lambda *a, **k: [])


def test_only_catalogue_tools_are_offered(monkeypatch):
    monkeypatch.setattr(settings, "stac_api_url", "")
    assert [s["function"]["name"] for s in tools.registry()[0]] == ["resolve_location"]
    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    names = {s["function"]["name"] for s in tools.registry()[0]}
    assert names == {"resolve_location", "show_scenes", "count_scenes", "list_products", "bhd_command", "read_library"}


def test_stac_public_url_falls_back_to_the_api_url(monkeypatch):
    monkeypatch.setattr(settings, "stac_api_url", "")
    monkeypatch.setattr(settings, "stac_public_url", "")
    assert tools.stac_public_url() is None
    # A STAC API this server reaches by its container name, with no public one set.
    monkeypatch.setattr(settings, "stac_api_url", "http://stac-api:8082/")
    assert tools.stac_public_url() == "http://stac-api:8082"
    # The public address wins for the browser; searches still use the local one.
    monkeypatch.setattr(settings, "stac_public_url", "https://stac.example.org/")
    assert tools.stac_public_url() == "https://stac.example.org"
    assert settings.stac_api_url == "http://stac-api:8082/"


def test_catalogue_reads_portal_names_from_items(fake_stac):
    cat = {c.id: c for c in asyncio.run(tools.catalogue())}
    assert cat["resourcesat-2a-liss4-mx23"].satellite == "ResourceSat-2A"
    assert cat["resourcesat-2a-awifs"].satellite == "ResourceSat-2A"
    assert cat["sentinel-2b-msi"].satellite == "Sentinel-2B"
    assert cat["resourcesat-2-liss4-mx23"].sensor == "LISS4(MX23)"


def test_a_satellite_no_longer_flying_is_offered(fake_stac):
    """Every collection the catalogue holds is offered, a mission that has
    ended included: its past scenes can still be found and ordered."""
    cat = asyncio.run(tools.catalogue())
    assert "sentinel-1b-sar-iw" in {c.id for c in cat}
    asyncio.run(tools.search_catalog("2019-01-01", "2019-01-31", 1, 1, 2, 2, satellite="Sentinel-1B"))
    assert fake_stac[0]["collections"] == ["sentinel-1b-sar-iw"]


def test_a_search_naming_no_satellite_lists_every_collection(fake_stac):
    asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert fake_stac[0]["collections"] == [
        "sentinel-2b-msi", "resourcesat-2-liss4-mx23", "resourcesat-2a-liss4-mx23", "resourcesat-2a-awifs",
        "sentinel-1b-sar-iw",
    ]


def test_the_archive_list_includes_every_satellite(fake_stac, monkeypatch):
    from bhoonidhi_api import query

    monkeypatch.setattr(query, "_with_scenes", set())
    monkeypatch.setattr(query.archive, "read", lambda *a, **k: [
        {"satellite": "Sentinel-2B", "collections": [{"Sentinel-2B_MSI_Level-2A": {"sensor": "MSI"}}]},
        {"satellite": "Sentinel-1B", "collections": [{"Sentinel-1B_SAR(IW)_GRD": {"sensor": "SAR(IW)"}}]},
        {"satellite": "NOVASAR-1", "collections": [{"Novasar-1_SAR(All)": {"sensor": "SAR(All)"}}]},
    ])
    listed = asyncio.run(query.archive_list(asyncio.run(tools.catalogue())))
    assert [s["satellite"] for s in listed] == ["Sentinel-2B", "Sentinel-1B", "NOVASAR-1"]


def test_search_shapes_items_and_filters_collections(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 91.0, 25.0, 92.5, 26.5, satellite="Sentinel-2B", max_resolution_m=10,
    ))
    assert out["status"] == "ok" and out["source"] == "catalogue"
    assert out["returned"] == 1 and out["total"] == 1 and out["count"] == 1
    assert out["by_satellite"] == {"Sentinel-2B MSI": 1}
    assert out["searched"]["satellites"] == ["Sentinel-2B MSI"] and out["searched"]["area"] == "box"
    scene = out["scenes"][0]
    assert scene["id"] == "SEN2B_MSI_x"
    assert scene["availability"] == "Archived"
    assert scene["quicklook_url"] == "https://bhoonidhi.nrsc.gov.in/q/x.jpg"
    assert scene["footprint"]["type"] == "Polygon"
    body = fake_stac[0]
    assert body["collections"] == ["sentinel-2b-msi"]
    assert body["bbox"] == [91.0, 25.0, 92.5, 26.5]
    assert body["datetime"] == "2024-01-01T00:00:00Z/2024-01-31T23:59:59Z"
    assert body["limit"] == tools.MAX_SCENES == 1000
    assert body["filter"] == {"op": "<=", "args": [{"property": "gsd"}, 10]}
    assert "properties.SELECTION" in body["fields"]["include"]


def test_exact_name_does_not_widen(fake_stac):
    asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="resourcesat-2a", sensor="LISS-IV"))
    assert fake_stac[0]["collections"] == ["resourcesat-2a-liss4-mx23"]


def test_circle_is_searched_as_a_circle(fake_stac):
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", lat=26.2, lon=78.2, radius_km=5.8))
    assert out["searched"]["area"] == "circle"
    body = fake_stac[0]
    assert "bbox" not in body
    ring = body["intersects"]["coordinates"][0]
    assert ring[0] == ring[-1] and len(ring) == 65
    # Every vertex 5.8 km from the centre (haversine), to within 10 m.
    for lon, lat in ring:
        dlat, dlon = math.radians(lat - 26.2), math.radians(lon - 78.2)
        a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(26.2)) * math.cos(math.radians(lat)) * math.sin(dlon / 2) ** 2
        assert abs(2 * 6371.0088 * math.asin(math.sqrt(a)) - 5.8) < 0.01


def test_more_than_the_limit_is_counted_by_the_stac_api(monkeypatch):
    # "How far back does it go?" and "how many": the newest 1,000 cannot say,
    # so the STAC API counts every match of the same search.
    seen = _fake(monkeypatch, features=[{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)], more=True,
                 availability_counts={"direct_available": 5432})
    out = asyncio.run(tools.search_catalog("1990-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B",
                                           availability="Ready"))
    assert len(seen) == 1 and len(seen.counts) == 1
    main, count = seen[0], seen.counts[0]
    # The same scenes are counted: area, dates, collections and filters.
    for key in ("bbox", "datetime", "collections", "filter", "filter-lang"):
        assert count[key] == main[key]
    assert count["aggregations"] == ["total_count", "datetime_min", "collection_frequency"]
    assert out["more_available"] is True and out["returned"] == 3
    assert out["count"] == out["total"] == 5432
    assert out["oldest"] == "03-Jan-1997" and out["newest"] == "2024-01-01"
    assert out["by_satellite"] == {"Sentinel-2B MSI": 5432}
    # Availability is counted over the whole result, not read from the scenes returned.
    assert sorted(seen.availability) == sorted(a.value for a in tools.Availability)
    assert out["availability_summary"] == {"Ready": 5432} and "availability_of_newest" not in out
    assert "All 5,432 are in the Scenes tab" in out["note"]
    for_model = json.loads(tools.for_model("search_catalog", out))
    assert for_model["oldest"] == "03-Jan-1997" and "oldest_shown" not in for_model


def test_availability_falls_back_to_the_scenes_returned_when_the_stac_api_cannot_count_it(monkeypatch):
    _fake(monkeypatch, features=[{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)], more=True,
          availability_status=500)
    out = asyncio.run(tools.search_catalog("1990-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["count"] == 5432
    assert "availability_summary" not in out and out["availability_of_newest"] == {"Archived": 3}
    assert "newest 3 scenes" in out["note"]


def test_a_search_that_is_not_capped_is_not_counted_again(monkeypatch):
    seen = _fake(monkeypatch)
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert len(seen) == 1 and seen.counts == []
    assert out["count"] == out["total"] == 1 and "availability_summary" in out
    assert json.loads(tools.for_model("search_catalog", out))["oldest"] == "2024-01-01"


def test_a_count_the_stac_api_cannot_make_pushes_back(monkeypatch):
    seen = _fake(monkeypatch, features=[{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)], more=True,
                 count_status=400)
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert len(seen.counts) == 1
    assert out["status"] == "too_broad" and "scenes" not in out
    assert "Name a satellite or a sensor" in out["error"]


def test_novasar_all_gets_no_row_beside_its_named_product(monkeypatch):
    # The live STAC API over Gwalior in 2025 files the same 20 NovaSAR scenes
    # under "20m 2-Pol ScanSAR" and under "All"; its total counts them once.
    from bhoonidhi_api.names import Collection

    by_id = {
        "novasar-1-sar-20m-2pol-scansar": Collection("novasar-1-sar-20m-2pol-scansar", "novasar-1",
                                                     "Novasar-1", "SAR (20m 2-Pol ScanSAR)"),
        "novasar-1-sar-all": Collection("novasar-1-sar-all", "novasar-1", "Novasar-1", "SAR (All)"),
        "sentinel-2b-msi": Collection("sentinel-2b-msi", "sentinel-2b", "Sentinel-2B", "MSI"),
    }

    async def stac(method, path, json=None, timeout=60):
        assert path == "/aggregate"
        return {"aggregations": [
            {"name": "total_count", "value": 30},
            {"name": "datetime_min", "value": "2025-01-02T00:00:00Z"},
            {"name": "collection_frequency", "buckets": [
                {"key": "novasar-1-sar-20m-2pol-scansar", "frequency": 20},
                {"key": "novasar-1-sar-all", "frequency": 20},
                {"key": "sentinel-2b-msi", "frequency": 10},
            ]},
        ]}

    monkeypatch.setattr(tools, "_stac", stac)
    out = asyncio.run(tools._count_matches({"collections": list(by_id)}, by_id))
    assert out is not None
    assert out["by_satellite"] == {"Novasar-1 SAR (20m 2-Pol ScanSAR)": 20, "Sentinel-2B MSI": 10}

    # With no named NovaSAR product in the search, "All" is the only place
    # its scenes are counted.
    async def only_all(method, path, json=None, timeout=60):
        return {"aggregations": [
            {"name": "total_count", "value": 20},
            {"name": "collection_frequency", "buckets": [{"key": "novasar-1-sar-all", "frequency": 20}]},
        ]}

    monkeypatch.setattr(tools, "_stac", only_all)
    out = asyncio.run(tools._count_matches({"collections": ["novasar-1-sar-all"]}, by_id))
    assert out is not None
    assert out["by_satellite"] == {"Novasar-1 SAR (All)": 20}


def test_an_unreachable_count_leaves_the_newest_shown(monkeypatch):
    seen = _fake(monkeypatch, features=[{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)], more=True,
                 count_status=500)
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert len(seen.counts) == 1
    assert out["status"] == "ok" and out["count"] == "3+" and "total" not in out
    assert "newest 3 " in out["note"]
    # The model reads the oldest shown under its own name.
    for_model = json.loads(tools.for_model("search_catalog", out))
    assert for_model["oldest_shown"] == "2024-01-01" and "oldest" not in for_model


def test_the_query_form_search_is_counted_too(monkeypatch):
    seen = _fake(monkeypatch, features=[{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)], more=True)
    cat = asyncio.run(tools.catalogue())
    out = asyncio.run(tools.run_search(cat, [(tools.date(2024, 1, 1), tools.date(2024, 1, 31))],
                                       {"bbox": [1, 1, 2, 2]}, collections=None))
    assert len(seen.counts) == 1 and out["count"] == 5432


@pytest.mark.parametrize("area", [{}, {"minx": 68.0, "miny": 6.0, "maxx": 97.5, "maxy": 37.5}])
def test_every_satellite_over_india_or_everywhere_is_refused_before_searching(monkeypatch, area):
    seen = _fake(monkeypatch)
    out = asyncio.run(tools.search_catalog("1990-01-01", "2024-12-31", **area))
    assert out["status"] == "too_broad" and seen == [] and seen.counts == []
    assert "Name a satellite, a sensor or a product level" in out["error"]
    assert "search 20 years or less" in out["error"]


@pytest.mark.parametrize("area", [{}, {"minx": 68.0, "miny": 6.0, "maxx": 97.5, "maxy": 37.5}])
def test_every_satellite_over_india_or_everywhere_is_searched_across_20_years_or_less(monkeypatch, area):
    seen = _fake(monkeypatch)
    month = asyncio.run(tools.search_catalog("2026-10-01", "2026-10-31", **area))
    twenty = asyncio.run(tools.search_catalog("2006-01-01", "2025-12-31", **area))
    assert month["status"] == twenty["status"] == "ok" and len(seen) == 2
    # Date windows count by the days they cover, not by the span around them.
    mays = [{"start_date": f"{y}-05-01", "end_date": f"{y}-05-31"} for y in range(1990, 2026)]
    out = asyncio.run(tools.search_catalog(date_windows=mays, **area))
    assert out["status"] == "ok" and len(seen) == 3


@pytest.mark.parametrize("area", [{}, {"minx": 68.0, "miny": 6.0, "maxx": 97.5, "maxy": 37.5}])
def test_a_product_level_alone_searches_only_the_collections_that_hold_it(monkeypatch, area):
    seen = _fake(monkeypatch)
    out = asyncio.run(tools.search_catalog("1990-01-01", "2024-12-31", product_level="L2", **area))
    assert out["status"] == "ok" and len(seen) == 1
    assert seen[0]["collections"] == ["resourcesat-2-liss4-mx23", "resourcesat-2a-liss4-mx23"]
    assert seen[0]["filter"]["args"][1] == ["ResourceSat-2_LISS4(MX23)_L2", "ResourceSat-2A_LISS4(MX23)_L2"]


@pytest.mark.parametrize("area", [{}, {"minx": 68.0, "miny": 6.0, "maxx": 97.5, "maxy": 37.5}])
def test_a_resolution_limit_alone_is_searched_when_it_leaves_a_collection_out(monkeypatch, area):
    seen = _fake(monkeypatch)
    out = asyncio.run(tools.search_catalog("1990-01-01", "2024-12-31", max_resolution_m=10, **area))
    assert out["status"] == "ok" and len(seen) == 1
    assert "resourcesat-2a-awifs" not in seen[0]["collections"]
    # A limit every collection meets reads the whole catalogue, as no limit does.
    wide = asyncio.run(tools.search_catalog("1990-01-01", "2024-12-31", max_resolution_m=100, **area))
    assert wide["status"] == "too_broad" and len(seen) == 1


def test_a_named_satellite_or_a_smaller_area_is_searched(monkeypatch):
    seen = _fake(monkeypatch)
    # Half of India with every satellite counted in 28 s on the public STAC API.
    half = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 68.0, 21.0, 90.0, 32.0))
    everywhere = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", satellite="Sentinel-2B"))
    assert half["status"] == everywhere["status"] == "ok" and len(seen) == 2


def test_area_sizes():
    assert 2.6e6 < tools.area_km2({"bbox": [68.0, 21.0, 90.0, 32.0]}) < 2.8e6
    assert tools.too_wide(None) and tools.too_wide({"bbox": [68.0, 6.0, 97.5, 37.5]})
    # A 100 km circle, the largest the tools take.
    assert not tools.too_wide({"intersects": tools.circle_polygon(78.2, 26.2, 100)})


def test_a_scene_filed_under_two_products_comes_back_once(monkeypatch):
    # NovaSAR files a scene under a named product and again under "All".
    _fake(monkeypatch, features=[{**ITEM, "collection": "novasar-1-sar-all"}, ITEM])
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert out["returned"] == 1 and out["count"] == 1
    assert out["scenes"][0]["collection"] == "sentinel-2b-msi"
    assert out["by_satellite"] == {"Sentinel-2B MSI": 1}


def test_unknown_name_lists_the_real_ones(fake_stac):
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="WorldView-3"))
    assert out["status"] == "unknown_name"
    assert out["satellites"] == ["Sentinel-2B", "ResourceSat-2", "ResourceSat-2A", "Sentinel-1B"]
    assert fake_stac == []


def test_satellite_without_the_sensor(fake_stac):
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B", sensor="LISS-4"))
    assert out["status"] == "no_such_combination" and out["sensors"] == ["MSI"]


def test_the_archive_supplies_levels_a_sample_would_miss(monkeypatch):
    """A sample of the newest Sentinel-2A scenes can be all Level-1C; the
    portal's product list still offers Level-2A."""
    seen = _fake(monkeypatch)
    monkeypatch.setattr(tools.archive, "selections", lambda *a, **k: {
        "Sentinel-2B_MSI": ("Sentinel-2B_MSI_Level-1C", "Sentinel-2B_MSI_Level-2A"),
    })
    cat = {c.id: c for c in asyncio.run(tools.catalogue())}
    assert cat["sentinel-2b-msi"].products == ("Sentinel-2B_MSI_Level-1C", "Sentinel-2B_MSI_Level-2A")
    # A collection the archive does not mention keeps what its items showed.
    assert cat["resourcesat-2-liss4-mx23"].products == ("ResourceSat-2_LISS4(MX23)_L2",)
    assert seen == []


def _rate_limited(monkeypatch, turned_away: set[str], times: int):
    """A fake catalogue that answers 429 to the first `times` sample reads of
    each collection in `turned_away`, and counts the reads in flight."""
    tries: dict[str, int] = {}
    flight = {"now": 0, "most": 0}
    real = httpx.AsyncClient

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/collections":
            return httpx.Response(200, json=COLLECTIONS)
        body = json.loads(request.content)
        cid = body["collections"][0]
        flight["now"] += 1
        flight["most"] = max(flight["most"], flight["now"])
        await asyncio.sleep(0)
        flight["now"] -= 1
        tries[cid] = tries.get(cid, 0) + 1
        if cid in turned_away and tries[cid] <= times:
            return httpx.Response(429, headers={"Retry-After": "1"})
        sels = SELECTIONS.get(cid, [])
        if (body.get("filter") or {}).get("op") == "=":
            sels = [s for s in sels if s == body["filter"]["args"][1]]
        return httpx.Response(200, json={"features": [{"properties": {"SELECTION": s}} for s in sels]})

    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    monkeypatch.setattr(tools, "_catalogue_cache", None)
    monkeypatch.setattr(tools, "_retry_after", lambda r: 0.0)
    monkeypatch.setattr(tools.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    return tries, flight


def test_a_sample_read_turned_away_as_too_many_is_tried_again(monkeypatch):
    tries, _ = _rate_limited(monkeypatch, {"sentinel-2b-msi"}, times=2)
    cat = {c.id: c for c in asyncio.run(tools.catalogue())}
    assert cat["sentinel-2b-msi"].satellite == "Sentinel-2B"
    assert cat["sentinel-2b-msi"].products == ("Sentinel-2B_MSI_Level-1C", "Sentinel-2B_MSI_Level-2A")
    assert tries["sentinel-2b-msi"] >= 3
    assert tools._catalogue_cache is not None


def test_a_catalogue_load_with_a_failed_read_keeps_portal_names_and_is_not_kept(monkeypatch):
    _rate_limited(monkeypatch, {"sentinel-2b-msi"}, times=99)
    monkeypatch.setattr(tools.archive, "satellites", lambda *a, **k: ["Sentinel-2B", "ResourceSat-2"])
    cat = {c.id: c for c in asyncio.run(tools.catalogue())}
    # The portal's spelling, not "SENTINEL-2B".
    assert cat["sentinel-2b-msi"].satellite == "Sentinel-2B"
    # The next call reads the catalogue again rather than keep the gap.
    assert tools._catalogue_cache is None


def test_the_catalogue_load_reads_a_few_collections_at_a_time(monkeypatch):
    monkeypatch.setitem(COLLECTIONS, "collections", [
        _collection(f"c-{i}", f"sat-{i}", "MSI", 10.0, "2020-01-01") for i in range(30)
    ])
    _, flight = _rate_limited(monkeypatch, set(), times=0)
    asyncio.run(tools.catalogue())
    assert 1 <= flight["most"] <= tools._LOAD_READS_AT_ONCE


def test_product_level_filters_on_exact_selection_values(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B", product_level="L2A"))
    assert out["status"] == "ok"
    assert out["searched"]["product_level"] == ["L2A"]
    # Exact values, not a `like`: "%SLC" would also catch RSLC and GSLC.
    assert fake_stac[0]["filter"] == {
        "op": "in", "args": [{"property": "SELECTION"}, ["Sentinel-2B_MSI_Level-2A"]],
    }


def test_product_level_written_as_the_sensor_still_filters(fake_stac):
    asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B", sensor="Level-2A"))
    assert fake_stac[0]["filter"]["args"][1] == ["Sentinel-2B_MSI_Level-2A"]


def test_each_family_spells_its_levels_its_own_way(fake_stac):
    asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="ResourceSat-2", product_level="L2"))
    assert fake_stac[0]["filter"]["args"][1] == ["ResourceSat-2_LISS4(MX23)_L2"]


def test_a_level_the_satellite_does_not_have_says_what_it_has(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B", product_level="GRD"))
    assert out["status"] == "no_such_product_level"
    assert out["product_levels"] == ["Level-1C", "Level-2A"]
    assert fake_stac == []


def test_availability_filters_and_takes_plain_words(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, availability="Ready"))
    assert out["searched"]["availability"] == "Ready"
    assert fake_stac[0]["filter"] == {
        "op": "=", "args": [{"property": "bhoonidhi:availability"}, "direct_available"],
    }
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, availability="nonsense"))
    assert out["status"] == "invalid_request" and "Ready" in out["error"]


def test_covers_area_asks_for_containment(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 91.0, 25.0, 92.5, 26.5, covers_area=True))
    assert out["searched"]["covers_area"] is True
    f = fake_stac[0]["filter"]
    assert f["op"] == "s_contains" and f["args"][0] == {"property": "geometry"}
    ring = f["args"][1]["coordinates"][0]
    assert ring[0] == ring[-1] == [91.0, 25.0] and len(ring) == 5


def test_nothing_covers_the_area_says_how_many_overlap(monkeypatch):
    """An empty whole-area search says how many scenes overlap instead."""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/collections":
            return httpx.Response(200, json=COLLECTIONS)
        body = json.loads(request.content)
        if body.get("fields", {}).get("exclude") == ["geometry", "assets", "links"]:
            sels = SELECTIONS.get(body["collections"][0], [])
            if (body.get("filter") or {}).get("op") == "=":
                sels = [s for s in sels if s == body["filter"]["args"][1]]
            return httpx.Response(200, json={"features": [{"properties": {"SELECTION": s}} for s in sels]})
        calls.append(body)
        covering = any("s_contains" in json.dumps(body.get("filter", {})) for _ in [0])
        three = [{**ITEM, "id": f"SEN2B_MSI_{n}"} for n in range(3)]
        return httpx.Response(200, json={"features": [] if covering else three, "links": []})

    real = httpx.AsyncClient
    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    monkeypatch.setattr(tools, "_catalogue_cache", None)
    monkeypatch.setattr(tools.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))

    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 91.0, 25.0, 92.5, 26.5, covers_area=True))
    assert out["status"] == "none_cover_the_area"
    assert out["overlapping"] == 3
    assert "No single scene covers the whole area" in out["note"] and "3 scenes overlap" in out["note"]
    # The second call drops only the containment clause.
    assert len(calls) == 2 and "filter" not in calls[1]


def test_filters_combine_in_one_query(fake_stac):
    asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 91.0, 25.0, 92.5, 26.5, satellite="Sentinel-2B",
        product_level="Level-2A", availability="Ready", covers_area=True, max_resolution_m=10))
    f = fake_stac[0]["filter"]
    assert f["op"] == "and"
    assert [c["op"] for c in f["args"]] == ["<=", "in", "=", "s_contains"]


def test_a_limit_with_no_satellite_named_leaves_out_the_coarser_collections(fake_stac):
    """The STAC API would read every scene of a coarser collection to find
    none, so they are not sent; the gsd filter stays for the rest."""
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_resolution_m=6))
    body = fake_stac[0]
    assert body["collections"] == ["resourcesat-2-liss4-mx23", "resourcesat-2a-liss4-mx23"]
    assert body["filter"] == {"op": "<=", "args": [{"property": "gsd"}, 6]}
    assert out["searched"]["satellites"] == "all"


def test_a_limit_equal_to_a_collections_resolution_keeps_it(fake_stac):
    asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_resolution_m=10))
    assert fake_stac[0]["collections"] == [
        "sentinel-2b-msi", "resourcesat-2-liss4-mx23", "resourcesat-2a-liss4-mx23", "sentinel-1b-sar-iw",
    ]


def test_a_collection_with_two_resolutions_stays_when_its_finest_passes(fake_stac, monkeypatch):
    """AWiFS lists 100 m before 56 m here: its finest decides, not its first."""
    monkeypatch.setitem(COLLECTIONS, "collections", [
        {**c, "summaries": {**c["summaries"], "gsd": [100.0, 56.0]}} if c["id"] == "resourcesat-2a-awifs" else c
        for c in COLLECTIONS["collections"]
    ])
    asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_resolution_m=60))
    assert "resourcesat-2a-awifs" in fake_stac[0]["collections"]


def test_a_named_satellite_coarser_than_the_limit_is_not_searched(fake_stac):
    """Nothing can match, so no request is made (not even the whole-area
    retry), and the answer says why."""
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="ResourceSat-2A", sensor="AWIFS",
        max_resolution_m=10, covers_area=True))
    assert fake_stac == []
    assert out["status"] == "ok" and out["count"] == 0
    assert out["why_empty"] == ["ResourceSat-2A AWIFS is 56 m at its finest"]


def test_a_limit_finer_than_every_satellite_is_not_searched(fake_stac):
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_resolution_m=0.5))
    assert fake_stac == []
    assert out["why_empty"] == ["no satellite in the STAC API is finer than 0.5 m; the finest is 5.8 m"]


def test_one_date_window_needs_no_filter(fake_stac):
    """The ordinary case: the search's own datetime range says it all."""
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert out["searched"]["dates"] == "2024-01-01 to 2024-01-31"
    assert "filter" not in fake_stac[0]
    assert "date_windows" not in out["searched"]


def test_may_of_each_year_is_many_windows_not_one_span(fake_stac):
    """2016-05-01 to 2026-05-31 as one range would also return every June
    through April in between."""
    windows = [{"start_date": f"{y}-05-01", "end_date": f"{y}-05-31"} for y in range(2016, 2027)]
    out = asyncio.run(tools.search_catalog(
        "2016-05-01", "2026-05-31", 1, 1, 2, 2, date_windows=windows))
    body = fake_stac[0]
    # The wide datetime still bounds the query; the windows narrow it.
    assert body["datetime"] == "2016-05-01T00:00:00Z/2026-05-31T23:59:59Z"
    assert body["filter"]["op"] == "or" and len(body["filter"]["args"]) == 11
    first = body["filter"]["args"][0]
    assert first["op"] == "t_intersects"
    assert first["args"][1]["interval"] == ["2016-05-01T00:00:00Z", "2016-05-31T23:59:59Z"]
    # Stated so the answer can name what it covered.
    assert out["searched"]["dates"] == "May of 2016 to 2026, 11 windows"
    assert len(out["searched"]["date_windows"]) == 11


def test_a_season_reads_as_its_months(fake_stac):
    windows = [{"start_date": f"{y}-06-01", "end_date": f"{y}-09-30"} for y in (2024, 2025, 2026)]
    out = asyncio.run(tools.search_catalog(
        "2024-06-01", "2026-09-30", 1, 1, 2, 2, date_windows=windows))
    assert out["searched"]["dates"] == "June to September of 2024 to 2026, 3 windows"


def test_windows_that_are_not_one_repeating_period_are_listed(fake_stac):
    windows = [{"start_date": "2024-01-01", "end_date": "2024-01-31"},
               {"start_date": "2025-07-01", "end_date": "2025-08-15"}]
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2025-08-15", 1, 1, 2, 2, date_windows=windows))
    assert out["searched"]["dates"] == "2024-01-01 to 2024-01-31, 2025-07-01 to 2025-08-15"


def test_windows_combine_with_the_other_filters(fake_stac):
    windows = [{"start_date": f"{y}-05-01", "end_date": f"{y}-05-31"} for y in (2025, 2026)]
    asyncio.run(tools.search_catalog(
        "2025-05-01", "2026-05-31", 1, 1, 2, 2, satellite="Sentinel-2B",
        product_level="Level-2A", availability="Ready", date_windows=windows))
    f = fake_stac[0]["filter"]
    assert f["op"] == "and"
    assert [c["op"] for c in f["args"]] == ["or", "in", "="]


@pytest.mark.parametrize("windows, message", [
    ([{"start_date": "2024-01-01"}], "needs a start_date and an end_date"),
    ([{"start_date": "not-a-date", "end_date": "2024-01-31"}], "YYYY-MM-DD"),
    ([{"start_date": "2024-02-01", "end_date": "2024-01-01"}], "is before"),
    ([{"start_date": "2024-01-01", "end_date": "2024-01-31"}] * 201, "At most 200"),
])
def test_bad_date_windows(fake_stac, windows, message):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, date_windows=windows))
    assert out["status"] == "invalid_request" and message in out["error"]
    assert fake_stac == []


def test_an_empty_result_says_why_when_the_records_know(fake_stac_empty):
    """Sentinel-1B stopped in 2021; a search in 2023 must not read as if the
    area were never imaged."""
    out = asyncio.run(tools.search_catalog(
        "2023-01-01", "2023-12-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["count"] == 0
    assert out["why_empty"] == ["Sentinel-2B MSI has nothing after 2019-12-31"]


def test_an_empty_search_over_an_area_says_whether_the_scenes_are_elsewhere(fake_stac_empty):
    # "Why isn't Sentinel-1C there?": the same search with no area is counted.
    out = asyncio.run(tools.search_catalog(
        "2018-01-01", "2018-12-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["count"] == 0
    assert out["why_empty"] == ["5,432 scenes match the same satellites, products and dates elsewhere, "
                                "and none of them covers this area"]
    anywhere = fake_stac_empty.counts[-1]
    assert "bbox" not in anywhere and "intersects" not in anywhere
    assert anywhere["collections"] == fake_stac_empty[0]["collections"]


def test_an_empty_search_with_no_area_and_no_known_reason_says_nothing_extra(fake_stac_empty):
    out = asyncio.run(tools.search_catalog("2018-01-01", "2018-12-31", satellite="Sentinel-2B"))
    assert out["count"] == 0 and "why_empty" not in out


def test_every_search_names_what_the_catalogue_cannot_filter(fake_stac):
    """The result stays about the search; what the catalogue cannot filter is
    the agent's business, not a field on every result."""
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert "what_the_catalogue_does_not_hold" not in out


def test_the_prompt_names_what_the_catalogue_cannot_filter():
    """In the prompt, not in every search result: a list attached to every
    result gets recited in every answer, which crowds out the reply."""
    prompt = agent.system_prompt(cloud=True)
    assert "off-nadir" in prompt and "ascending or descending" in prompt
    assert "cloud cover or cloud percentage" not in prompt


def test_without_cloud_values_the_prompt_and_tool_are_as_before(monkeypatch):
    """A STAC API whose queryables list no cloud value gets today's explorer:
    cloud cover named as not recorded, quicklooks offered, no cloud limit."""
    prompt = agent.system_prompt(cloud=False)
    assert "No scene records cloud cover or cloud percentage (offer the quicklook" in prompt
    assert "max_cloud_pct" not in prompt and "ESA and USGS" not in prompt
    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    specs, _ = tools.registry(cloud=False)
    search = next(s for s in specs if s["function"]["name"] == "show_scenes")
    count = next(s for s in specs if s["function"]["name"] == "count_scenes")
    assert "max_cloud_pct" not in search["function"]["parameters"]["properties"]
    assert "max_cloud_pct" not in count["function"]["parameters"]["properties"]


def test_without_cloud_values_the_agent_is_told_cloud_is_not_recorded(fake_stac, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "CLOUD_COLLECTIONS", set())
    assert asyncio.run(tools.cloud_recorded()) is False
    # A saved turn with a cloud limit, run again, answers with the reason.
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_cloud_pct=10))
    assert out["status"] == "ok" and fake_stac == [] and tools._cloud_cache == {}


def test_a_stac_api_that_cannot_answer_counts_as_no_cloud_values(monkeypatch):
    async def stac(method, path, json=None, timeout=60):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    monkeypatch.setattr(tools, "_stac", stac)
    monkeypatch.setattr(tools, "_cloud_recorded_cache", None)
    assert asyncio.run(tools.cloud_recorded()) is False


def test_the_prompt_says_which_satellites_have_a_cloud_value():
    prompt = agent.system_prompt(cloud=True)
    assert "Sentinel-2 and Landsat" in prompt and "ESA and USGS" in prompt
    assert "ISRO's satellites have no cloud value." in prompt
    assert "'0.9% cloud'" in prompt
    assert "max_cloud_pct" in prompt and "left_out" in prompt and "cloud_values_from" in prompt


def test_no_cloud_limit_unless_the_user_asks(monkeypatch):
    """His rule (30 Nov 2026): no cloud filter by default. The prompt keeps
    the limit for cloud words, and a search without it filters nothing on
    cloud while each scene still carries its value."""
    prompt = agent.system_prompt(cloud=True)
    assert "Pass max_cloud_pct only when the user asks about cloud" in prompt
    assert "never add it to a search on your own" in prompt
    _fake(monkeypatch, features=[CLOUDY_ITEM])
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert "eo:cloud_cover" not in json.dumps(out["search"])
    assert "max_cloud_pct" not in out["searched"] and "left_out" not in out
    assert out["scenes"][0]["cloud_cover"] == 7.4
    assert tools._cloud_cache == {}


def test_a_cloud_limit_searches_only_collections_with_cloud_values(fake_stac):
    """Which collections carry a value comes from their queryables; the rest
    are left out and named."""
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-12-31", 1, 1, 2, 2, max_cloud_pct=10))
    body = fake_stac[0]
    assert body["collections"] == ["sentinel-2b-msi"]
    assert body["filter"] == {"op": "<=", "args": [{"property": "eo:cloud_cover"}, 10]}
    assert out["searched"]["max_cloud_pct"] == 10
    assert out["left_out"] == {
        "reason": "no cloud value in the STAC API",
        "satellites": ["ResourceSat-2", "ResourceSat-2A", "Sentinel-1B"],
    }
    # The search reaches back before the oldest value, so the date is given.
    assert out["cloud_values_from"] == {"Sentinel-2B": "2024-06-01"}
    # The Scenes tab's counts and pages reuse the search with its filter.
    assert out["search"]["filter"] == body["filter"]


def test_a_count_takes_the_cloud_limit_the_same_way(fake_stac):
    out = asyncio.run(tools.count_scenes(
        "2025-01-01", "2025-12-31", 1, 1, 2, 2, satellite="Sentinel-2B", max_cloud_pct=10))
    assert out["status"] == "ok" and out["searched"]["max_cloud_pct"] == 10
    assert fake_stac.counts[0]["collections"] == ["sentinel-2b-msi"]
    assert fake_stac.counts[0]["filter"] == {"op": "<=", "args": [{"property": "eo:cloud_cover"}, 10]}


def test_a_cloud_limit_inside_the_dates_with_values_gives_no_start_date(fake_stac):
    out = asyncio.run(tools.search_catalog("2025-01-01", "2025-12-31", 1, 1, 2, 2, max_cloud_pct=10))
    assert "cloud_values_from" not in out


def test_an_empty_cloud_search_before_the_values_says_when_they_start(monkeypatch):
    _fake(monkeypatch, features=[])
    out = asyncio.run(tools.search_catalog(
        "2021-01-01", "2021-12-31", 1, 1, 2, 2, satellite="Sentinel-2B", max_cloud_pct=10))
    assert out["count"] == 0
    assert out["why_empty"] == [
        "Sentinel-2B cloud values start on 2024-06-01, though its scenes go back further"]


def test_an_empty_cloud_search_with_values_inside_the_dates_gives_no_start_reason(monkeypatch):
    _fake(monkeypatch, features=[])
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-12-31", 1, 1, 2, 2, satellite="Sentinel-2B", max_cloud_pct=10))
    assert out["count"] == 0
    assert not any("cloud values start" in reason for reason in out.get("why_empty", []))


def test_each_satellite_whose_cloud_values_start_late_gets_its_own_reason():
    """A satellite with no scenes in the period gets only the reason about
    its first scene; one with scenes but no cloud values yet gets the
    cloud-values reason."""
    def msi(satellite, start):
        return tools.names.Collection(
            id=f"{satellite.lower()}-msi", platform=satellite.lower(), satellite=satellite,
            sensor="MSI", start=start)

    cat = [msi("Sentinel-2A", "2015-06-23"), msi("Sentinel-2B", "2017-03-07"),
           msi("Sentinel-2C", "2025-02-23")]
    since = {"Sentinel-2A": "2023-12-14", "Sentinel-2B": "2023-12-14", "Sentinel-2C": "2025-02-23"}
    out = tools._nothing_found(cat, [(date(2021, 1, 1), date(2021, 12, 31))], since)
    assert out is not None
    assert out["why_empty"] == [
        "Sentinel-2C MSI starts on 2025-02-23",
        "Sentinel-2A cloud values start on 2023-12-14, though its scenes go back further",
        "Sentinel-2B cloud values start on 2023-12-14, though its scenes go back further",
    ]


def test_a_cloud_limit_combines_with_the_other_filters(fake_stac):
    asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B",
        product_level="Level-2A", max_resolution_m=10, max_cloud_pct=5))
    f = fake_stac[0]["filter"]
    assert [c["op"] for c in f["args"]] == ["<=", "<=", "in"]
    assert f["args"][1] == {"op": "<=", "args": [{"property": "eo:cloud_cover"}, 5]}


def test_a_named_satellite_with_no_cloud_value_is_not_searched(fake_stac):
    out = asyncio.run(tools.search_catalog(
        "2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="ResourceSat-2A", sensor="LISS-IV", max_cloud_pct=10))
    assert fake_stac == []
    assert out["count"] == 0 and out["search"] is None
    assert out["why_empty"] == ["ResourceSat-2A LISS4(MX23) has no cloud value in the STAC API"]
    assert "left_out" not in out


def test_a_cloud_limit_with_no_values_anywhere_says_so(fake_stac, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "CLOUD_COLLECTIONS", set())
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_cloud_pct=10))
    assert fake_stac == []
    assert out["why_empty"] == ["no satellite in the STAC API has a cloud value"]


def test_a_cloud_limit_out_of_range_is_refused(fake_stac):
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, max_cloud_pct=120))
    assert out["status"] == "invalid_request" and "between 0 and 100" in out["error"]


def test_no_cloud_limit_reads_no_queryables(fake_stac):
    asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2))
    assert tools._cloud_cache == {}
    assert "eo:cloud_cover" not in json.dumps(fake_stac[0].get("filter"))


def test_a_queryables_read_turned_away_is_tried_again(monkeypatch):
    calls = []

    async def stac(method, path, json=None, timeout=60):
        calls.append(path)
        if len(calls) == 1:
            request = httpx.Request(method, f"http://stac.test{path}")
            response = httpx.Response(429, headers={"retry-after": "0"}, request=request)
            raise httpx.HTTPStatusError("429", request=request, response=response)
        return {"properties": {tools.CLOUD_COVER: {}}}

    monkeypatch.setattr(tools, "_stac", stac)
    monkeypatch.setattr(tools, "_cloud_cache", {})
    monkeypatch.setattr(tools, "_cloud_recorded_cache", (time.monotonic(), True))
    cat = [tools.names.Collection(
        id="sentinel-2b-msi", platform="sentinel-2b", satellite="Sentinel-2B", sensor="MSI")]
    assert asyncio.run(tools.with_cloud_values(cat)) == {"sentinel-2b-msi"}
    assert len(calls) == 2


def test_the_dates_values_start_are_given_per_satellite(monkeypatch):
    """The first release: Sentinel-2 from 14 Dec 2023, Landsat 8 from March
    2017, Landsat 9 from April 2022. A search from 2020 names the two that
    start later, each with its own date, and not Landsat 8."""
    firsts = {"sentinel-2a-msi": "2023-12-14", "sentinel-2b-msi": "2023-12-14",
              "landsat-8-oli-tirs": "2017-03-02", "landsat-9-oli-tirs": "2022-04-05"}

    async def first(cid):
        return firsts[cid]

    monkeypatch.setattr(tools, "_first_cloud_value", first)
    cat = [tools.names.Collection(id=cid, platform=cid, satellite=sat, sensor="x") for cid, sat in [
        ("sentinel-2a-msi", "Sentinel-2A"), ("sentinel-2b-msi", "Sentinel-2B"),
        ("landsat-8-oli-tirs", "LandSat-8"), ("landsat-9-oli-tirs", "LandSat-9")]]
    since = asyncio.run(tools.cloud_values_from(cat, date(2020, 1, 1)))
    assert since == {"LandSat-9": "2022-04-05", "Sentinel-2A": "2023-12-14", "Sentinel-2B": "2023-12-14"}
    assert asyncio.run(tools.cloud_values_from(cat, date(2024, 1, 1))) == {}


@pytest.mark.parametrize("stored, shown", [
    (43.4018931589477, 43.4), (3.58, 3.58), (0.9, 0.9), (0.0, 0), (12.346, 12.35), (100.0, 100),
])
def test_a_cloud_value_is_shown_with_at_most_two_decimals(stored, shown):
    assert tools.cloud_shown(stored) == shown
    assert json.dumps(tools.cloud_shown(stored)) == json.dumps(shown)


def test_a_scene_carries_its_cloud_value_and_operator_record(monkeypatch):
    _fake(monkeypatch, features=[CLOUDY_ITEM, {**ITEM, "id": "no-value"}])
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    with_value, without = out["scenes"]
    assert with_value["cloud_cover"] == 7.4
    assert with_value["operator_record"] == {"href": ESA_RECORD["href"], "title": ESA_RECORD["title"]}
    assert without["cloud_cover"] is None and without["operator_record"] is None
    # The items' links are asked for, so the via link arrives.
    assert "links" in tools._FIELDS["include"] and "exclude" not in tools._FIELDS
    sample = json.loads(tools.for_model("search_catalog", out))["sample_scenes"]
    assert sample[0]["cloud_pct"] == 7.4 and "cloud_pct" not in sample[1]


def test_the_model_sees_the_shown_value_and_the_scene_keeps_the_stored_one(monkeypatch):
    long = {**CLOUDY_ITEM, "properties": {**CLOUDY_ITEM["properties"], tools.CLOUD_COVER: 43.4018931589477}}
    _fake(monkeypatch, features=[long])
    out = asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["scenes"][0]["cloud_cover"] == 43.4018931589477
    assert json.loads(tools.for_model("search_catalog", out))["sample_scenes"][0]["cloud_pct"] == 43.4


def test_date_windows_alone_are_enough(fake_stac):
    """A model that sends only date_windows gets a search, not a
    missing-argument error; the windows already say the dates."""
    out = asyncio.run(tools.search_catalog(
        minx=1, miny=1, maxx=2, maxy=2,
        date_windows=[{"start_date": "2025-05-01", "end_date": "2025-05-31"},
                      {"start_date": "2026-05-01", "end_date": "2026-05-31"}]))
    assert out["status"] == "ok"
    assert out["searched"]["dates"] == "May of 2025 to 2026, 2 windows"
    assert fake_stac[0]["datetime"] == "2025-05-01T00:00:00Z/2026-05-31T23:59:59Z"


def test_a_search_with_no_dates_at_all_is_refused(fake_stac):
    out = asyncio.run(tools.search_catalog(minx=1, miny=1, maxx=2, maxy=2))
    assert out["status"] == "invalid_request" and "date" in out["error"]
    assert fake_stac == []


@pytest.mark.parametrize("args, message", [
    ({"start_date": "2024-02-01", "end_date": "2024-01-01"}, "before"),
    ({"minx": 2, "miny": 1, "maxx": 1, "maxy": 2}, "inverted"),
    ({"minx": 1, "miny": 1, "maxx": 2}, "all four"),
    ({"minx": 1, "miny": 1, "maxx": 2, "maxy": 2, "lat": 1, "lon": 1}, "not both"),
    ({"lat": 1}, "both lat and lon"),
    ({"lat": 1, "lon": 1, "radius_km": 500}, "between 1 and 100"),
])
def test_bad_input(fake_stac, args, message):
    call = {"start_date": "2024-01-01", "end_date": "2024-01-31", **args}
    out = asyncio.run(tools.search_catalog(**call))
    assert out["status"] == "invalid_request" and message in out["error"]
    assert fake_stac == []


def test_model_gets_a_summary_not_every_scene(fake_stac):
    many = [{**ITEM, "id": f"S{i}"} for i in range(40)]
    out = {**asyncio.run(tools.search_catalog("2024-01-01", "2024-01-31", 1, 1, 2, 2)), "scenes": [
        tools._item_to_scene(i) for i in many]}
    text = json.loads(tools.for_model("search_catalog", out))
    assert "scenes" not in text and len(text["sample_scenes"]) == 10
    assert set(text["sample_scenes"][0]) == {"id", "date_of_pass", "selection", "availability"}
    assert tools.for_model("resolve_location", {"found": True}) == '{"found": true}'


def test_bhd_command_uses_portal_names(fake_stac):
    out = asyncio.run(tools.bhd_command(
        "2024-01-01", "2024-01-31", satellite="resourcesat", sensor="LISS-4",
        minx=91.0, miny=25.0, maxx=92.5, maxy=26.5, scene_ids=["A", "B"], name="Shillong Jan",
    ))
    cmds = [s["command"] for s in out["steps"]]
    assert cmds[0] == "uvx bhoonidhi-downloader@0.6.0 auth login"
    create = shlex.split(cmds[1])
    assert create[:6] == ["uvx", "bhoonidhi-downloader@0.6.0", "query", "create", "2024-01-01", "2024-01-31"]
    sats = [create[i + 1] for i, a in enumerate(create) if a == "--sat"]
    assert sats == ["ResourceSat-2:LISS4(MX23)", "ResourceSat-2A:LISS4(MX23)"]
    assert create[create.index("--minx") + 1] == "91.0"
    assert create[create.index("--name") + 1] == "Shillong Jan"
    slug = create[create.index("--slug") + 1]
    assert re.fullmatch(r"search-2024-01-01-[0-9a-f]{6}", slug)
    assert create[-1] == "--plain"
    assert shlex.split(cmds[2])[4:] == [slug, "--out", "./bhoonidhi", "--plain", "--select", "A,B"]
    assert shlex.split(cmds[3])[2:] == ["query", "rm", slug]
    assert "<slug>" not in "".join(cmds)


def test_bhd_command_circle(fake_stac):
    out = asyncio.run(tools.bhd_command("2024-01-01", "2024-01-31", satellite="Sentinel-2B", lat=26.2, lon=78.2, radius_km=5.8))
    create = shlex.split(out["steps"][1]["command"])
    assert create[create.index("--lat") + 1 : create.index("--lat") + 6] == ["26.2", "--lon", "78.2", "--radius", "5.8"]
    assert "--minx" not in create


def test_bhd_command_needs_a_name_and_an_area(fake_stac):
    assert asyncio.run(tools.bhd_command("2024-01-01", "2024-01-31", minx=1, miny=1, maxx=2, maxy=2))["status"] == "invalid_request"
    assert asyncio.run(tools.bhd_command("2024-01-01", "2024-01-31", satellite="Sentinel-2B"))["status"] == "invalid_request"


def test_one_scene_hands_off_its_day_middle_and_id(fake_stac):
    from bhoonidhi_api import query

    scene = tools._item_to_scene({**ITEM, "properties": {**ITEM["properties"], "DOP": "01-Jan-2024"}})
    out = query.scene_handoff(scene, asyncio.run(tools.catalogue()))
    lines = out["bhd"].splitlines()
    assert lines[0] == "uvx bhoonidhi-downloader@0.6.0 auth login"
    create = shlex.split(lines[1])
    assert create[:12] == ["uvx", "bhoonidhi-downloader@0.6.0", "query", "create",
                           "2024-01-01", "2024-01-01", "--sat", "Sentinel-2B", "--sen", "MSI", "--prod", "Level-2A"]
    assert create[create.index("--lat") + 1 : create.index("--lat") + 6] == ["25.5", "--lon", "91.5", "--radius", "5"]
    slug = create[create.index("--slug") + 1]
    assert re.fullmatch(r"sentinel-2b-msi-2024-01-01-[0-9a-f]{6}", slug)
    assert create[-1] == "--plain"
    assert shlex.split(lines[2])[2:] == [
        "query", "download", slug, "--out", "./bhoonidhi", "--select", "SEN2B_MSI_x", "--plain",
    ]
    assert shlex.split(lines[3])[2:] == ["query", "rm", slug]
    assert "<slug>" not in out["bhd"]
    assert out["prompt"] == (
        "Using the bhoonidhi MCP tools, save a search for Sentinel-2B MSI Level-2A on 2024-01-01 "
        "around 25.5, 91.5 (5 km), then download only scene SEN2B_MSI_x."
    )


def test_a_scene_without_a_footprint_cannot_be_handed_off(fake_stac):
    from bhoonidhi_api import query

    scene = {**tools._item_to_scene(ITEM), "footprint": None}
    assert query.scene_handoff(scene, asyncio.run(tools.catalogue()))["status"] == "invalid_request"


def test_chosen_scenes_hand_off_one_search_and_their_ids(fake_stac):
    from bhoonidhi_api import query

    a = tools._item_to_scene({**ITEM, "properties": {**ITEM["properties"], "DOP": "01-Jan-2024"}})
    b = tools._item_to_scene({
        **ITEM, "id": "SEN2B_MSI_y",
        "geometry": {"type": "Polygon", "coordinates": [[[93, 27], [94, 27], [94, 26], [93, 26], [93, 27]]]},
        "properties": {**ITEM["properties"], "DOP": "15-Mar-2024"},
    })
    out = query.scenes_handoff([a, b], asyncio.run(tools.catalogue()))
    lines = out["bhd"].splitlines()
    assert lines[0] == "uvx bhoonidhi-downloader@0.6.0 auth login"
    create = shlex.split(lines[1])
    # Their days as one range, their product once, a box around their middles.
    assert create[2:13] == ["query", "create", "2024-01-01", "2024-03-15",
                            "--sat", "Sentinel-2B", "--sen", "MSI", "--prod", "Level-2A", "--minx"]
    assert create[12:20] == ["--minx", "91.49", "--maxx", "93.51", "--miny", "25.49", "--maxy", "26.51"]
    slug = create[create.index("--slug") + 1]
    assert re.fullmatch(r"scenes-2024-01-01-[0-9a-f]{6}", slug)
    assert shlex.split(lines[2])[2:] == [
        "query", "download", slug, "--out", "./bhoonidhi", "--select", "SEN2B_MSI_x,SEN2B_MSI_y", "--plain",
    ]
    assert shlex.split(lines[3])[2:] == ["query", "rm", slug]
    assert out["prompt"] == (
        "Using the bhoonidhi MCP tools, save a search for Sentinel-2B MSI Level-2A from 2024-01-01 to 2024-03-15 "
        "in the box minx 91.49, miny 25.49, maxx 93.51, maxy 26.51, then download only these 2 scenes: "
        "SEN2B_MSI_x, SEN2B_MSI_y."
    )


def test_chosen_scenes_are_capped(fake_stac):
    from bhoonidhi_api import query

    scene = tools._item_to_scene(ITEM)
    many = [{**scene, "id": f"s{i}"} for i in range(query.MAX_SELECT + 1)]
    assert query.scenes_handoff(many, asyncio.run(tools.catalogue()))["status"] == "invalid_request"
    assert query.scenes_handoff([], asyncio.run(tools.catalogue()))["status"] == "invalid_request"


def _cell(scene_id: str, **props) -> str | None:
    return tools._item_to_scene({**ITEM, "id": scene_id, "properties": props})["grid_cell"]


def test_grid_cell_names_the_tile_or_the_path_and_row():
    assert _cell("SEN2B_MSI_x", SENSOR="MSI", TILE_ID="T43RGM") == "MSI T43RGM"
    assert _cell("R2311NOV2026080761009600051PSANSTUC00GTDF", SENSOR="LIS3", PATHNO="96", SCENE_NO="51") == "LIS3 96/51"
    assert _cell("L9O17NOV2026000000001460040PSANSTUC00GTDF", SENSOR="OLI", PATHNO=146, SCENE_NO=40) == "OLI 146/40"


def test_grid_cell_keeps_the_part_of_a_liss4_or_awifs_scene():
    assert _cell("RAF30OCT2026051350009600051SSANSTUC00GTDA", SENSOR="LIS4", PATHNO="96", SCENE_NO="51") == "LIS4 96/51 A"
    spelled = "R2A_AWIF_-_30-OCT-2026_96_51_C_SAN_51350_30-OCT-2026_PLD_51350_1_000_4"
    assert _cell(spelled, SENSOR="AWIF", PATHNO="96", SCENE_NO="51") == "AWIF 96/51 C"
    old = "RS2_AWIF_-_21-NOV-2026_98_50_F_SAN_80903_21-NOV-2026_PLD_80903_1_000_432_SAN_PLD _1_80903_1"
    assert _cell(old, SENSOR="AWIF", PATHNO="98", SCENE_NO="50") == "AWIF 98/50 F"


def test_grid_cell_is_none_without_a_grid():
    assert _cell("E04_SAR_MRS_x", SENSOR="SAR", PATHNO="-999", SCENE_NO="-999") is None
    assert _cell("JPSS1_VIIRS_x", SENSOR="VIR") is None
    assert _cell("x", SENSOR="LIS3", PATHNO="", SCENE_NO="51") is None


def test_resolve_location_uses_the_palette_search(monkeypatch):
    async def search(q, limit):
        assert (q, limit) == ("Gwalior", 1)
        return [{"name": "Gwalior", "detail": "Gwalior, Madhya Pradesh, India", "lat": 26.2, "lon": 78.2,
                 "bbox": {"west": 78.0, "south": 26.0, "east": 78.4, "north": 26.4}}]

    monkeypatch.setattr(tools.geocode, "search", search)
    out = asyncio.run(tools.resolve_location("Gwalior"))
    assert out["found"] and out["name"] == "Gwalior, Madhya Pradesh, India"
    assert out["bbox"] == {"minx": 78.0, "miny": 26.0, "maxx": 78.4, "maxy": 26.4}


def test_parse_arguments_repairs_stray_quote_after_number():
    from bhoonidhi_api.agent import parse_arguments

    bad = '{"start_date":"2024-01-01","minx":91.72,"maxy":25.7359931","satellite":"Sentinel-2"}'
    assert parse_arguments(bad) == {
        "start_date": "2024-01-01", "minx": 91.72, "maxy": 25.7359931, "satellite": "Sentinel-2",
    }
    # String values ending in a digit are left alone.
    assert parse_arguments('{"end_date":"2024-01-31"}') == {"end_date": "2024-01-31"}
    assert parse_arguments('{"maxy":-1.5e3"}') == {"maxy": -1500.0}
    assert parse_arguments("") == {}
    assert parse_arguments('{"a": [1, 2') is None


def test_one_satellite_gets_separate_flags_several_get_packed_values():
    assert tools.sat_args(["Sentinel-2B:MSI:Level-2A"]) == [
        "--sat", "Sentinel-2B", "--sen", "MSI", "--prod", "Level-2A"]
    assert tools.sat_args(["Sentinel-2B"]) == ["--sat", "Sentinel-2B"]
    assert tools.sat_args(["CartoSat-3::PAN"]) == ["--sat", "CartoSat-3", "--prod", "PAN"]
    assert tools.sat_args(["A:X", "B", "A:X"]) == ["--sat", "A:X", "--sat", "B"]


# ResourceSat-2A AWIFS holds a product with no suffix beside a named one, as
# the portal's ResourceSat AWIFS sensors do.
AWIFS = ["ResourceSat-2A_AWIFS", "ResourceSat-2A_AWIFS_L2"]


def test_a_suffixless_scene_beside_named_products_hands_off_as_others(fake_stac, monkeypatch):
    from bhoonidhi_api import query

    monkeypatch.setitem(SELECTIONS, "resourcesat-2a-awifs", AWIFS)
    scene = tools._item_to_scene({
        **ITEM, "id": "R2A_AWIFS_x", "collection": "resourcesat-2a-awifs",
        "properties": {**ITEM["properties"], "SATELLITE": "IRS-R2A", "SENSOR": "AWIFS",
                       "SELECTION": "ResourceSat-2A_AWIFS", "DOP": "01-Jan-2024"},
    })
    out = query.scene_handoff(scene, asyncio.run(tools.catalogue()))
    create = shlex.split(out["bhd"].splitlines()[1])
    assert create[6:12] == ["--sat", "ResourceSat-2A", "--sen", "AWIFS", "--prod", "Others"]
    assert "ResourceSat-2A AWIFS Others on 2024-01-01" in out["prompt"]


def test_others_in_a_query_selects_only_the_suffixless_product(fake_stac, monkeypatch):
    from bhoonidhi_api import query

    monkeypatch.setitem(SELECTIONS, "resourcesat-2a-awifs", AWIFS)
    checked = query.check(
        {"items": [{"satellite": "ResourceSat-2A", "sensor": "AWIFS", "product": "Others"}]},
        asyncio.run(tools.catalogue()),
    )
    assert checked.selections == ["ResourceSat-2A_AWIFS"]
    assert checked.sat_values == ["ResourceSat-2A:AWIFS:Others"]


def test_the_archive_list_names_others_and_keeps_unlisted_products(fake_stac, monkeypatch):
    from bhoonidhi_api import query

    monkeypatch.setitem(SELECTIONS, "resourcesat-2a-awifs", [*AWIFS, "ResourceSat-2A_AWIFS_L1"])
    monkeypatch.setattr(query, "_with_scenes", set(AWIFS) | {"ResourceSat-2A_AWIFS_L1"})
    monkeypatch.setattr(query.archive, "read", lambda *a, **k: [{"satellite": "ResourceSat-2A", "collections": [
        {"ResourceSat-2A_AWIFS_L2": {"sensor": "AWIFS", "sat_value": "ResourceSat-2A:AWIFS:L2"}},
        {"ResourceSat-2A_AWIFS": {"sensor": "AWIFS", "sat_value": "ResourceSat-2A:AWIFS:Others"}},
    ]}])
    listed = asyncio.run(query.archive_list(asyncio.run(tools.catalogue())))
    products = {p["selection"]: p for p in listed[0]["products"]}
    assert products["ResourceSat-2A_AWIFS_L2"]["product"] == "L2"
    assert products["ResourceSat-2A_AWIFS"]["product"] == "Others"
    # The catalogue holds scenes of a product the portal no longer lists.
    assert products["ResourceSat-2A_AWIFS_L1"]["product"] == "L1"
    assert products["ResourceSat-2A_AWIFS_L1"]["description"] == "No longer in the portal's product list"
    assert products["ResourceSat-2A_AWIFS_L1"]["has_scenes"] is True
    assert products["ResourceSat-2A_AWIFS_L1"]["start"] == "12/07/2016"
    assert products["ResourceSat-2A_AWIFS_L1"]["resolution_m"] == "56"


def test_a_suffixless_product_the_portal_dropped_is_found_in_the_catalogue(fake_stac, monkeypatch):
    """IRS-1A's original LISS1 product left the portal's list but its scenes
    stay in the catalogue, where a sample of the newest scenes may miss them."""
    from bhoonidhi_api.names import Collection

    monkeypatch.setitem(SELECTIONS, "resourcesat-2a-awifs", AWIFS)
    awifs = Collection(id="resourcesat-2a-awifs", platform="resourcesat-2a", satellite="ResourceSat-2A",
                       sensor="AWIFS", products=("ResourceSat-2A_AWIFS_L2",))
    msi = Collection(id="sentinel-2b-msi", platform="sentinel-2b", satellite="Sentinel-2B", sensor="MSI",
                     products=("Sentinel-2B_MSI_Level-1C", "Sentinel-2B_MSI_Level-2A"))
    out = asyncio.run(tools._with_unlisted_bare_products([awifs, msi]))
    assert out[0].products == ("ResourceSat-2A_AWIFS_L2", "ResourceSat-2A_AWIFS")
    assert out[1] == msi


@pytest.mark.parametrize("area", [None, {"kind": "box", "west": 68.0, "south": 6.0, "east": 97.5, "north": 37.5}])
def test_the_query_form_flags_every_satellite_over_india_or_everywhere(fake_stac, area):
    from bhoonidhi_api import query

    cat = asyncio.run(tools.catalogue())
    dates = {"from": "1990-01-01", "to": "2024-12-31"}
    checked = query.check({"dates": dates, "area": area}, cat)
    assert not checked.ok and [p["field"] for p in checked.problems] == ["items"]
    # A satellite, or a smaller area, is searched.
    assert query.check({"dates": dates, "area": area, "items": [{"satellite": "Sentinel-2B"}]}, cat).ok
    gwalior = {"kind": "box", "west": 77.9, "south": 26.0, "east": 78.4, "north": 26.4}
    assert query.check({"dates": dates, "area": gwalior}, cat).ok
    # So is a resolution limit that leaves a collection out; one every
    # collection meets is flagged like no limit.
    assert query.check({"dates": dates, "area": area, "max_resolution_m": 10}, cat).ok
    assert not query.check({"dates": dates, "area": area, "max_resolution_m": 100}, cat).ok
    # And dates that span 20 years or less.
    assert query.check({"dates": {"from": "2026-10-01", "to": "2026-10-31"}, "area": area}, cat).ok


def test_a_query_turn_answer_gives_the_real_count():
    from bhoonidhi_api import query

    result = {"status": "ok", "scenes": [{}] * 3, "count": 5432, "oldest": "03-Jan-1997", "newest": "01-Jan-2024",
              "by_satellite": {"Sentinel-2B MSI": 5432}, "availability_of_newest": {"Archived": 3}}
    assert query.answer(result) == (
        "5,432 scenes, 03-Jan-1997 to 01-Jan-2024: Sentinel-2B MSI 5,432. Of the newest 3: 3 Archived.")
    assert query.answer({"status": "too_broad", "error": tools.TOO_BIG_TO_COUNT}) == tools.TOO_BIG_TO_COUNT


def test_the_download_note_gives_every_scene_the_query_found(fake_stac):
    from bhoonidhi_api import query

    cat = asyncio.run(tools.catalogue())
    q = {"dates": {"from": "2024-01-01", "to": "2024-01-31"}, "items": [{"satellite": "Sentinel-2B"}],
         "area": {"kind": "box", "west": 77.9, "south": 26.0, "east": 78.4, "north": 26.4}}
    ids = [f"s{i}" for i in range(1000)]
    assert "This query found 13,909 scenes, too many to list" in query.bhd_steps(q, ids, cat, 13909)["note"]
    # Without a total, the scenes it returned are all there is to go on.
    assert "This query found 1,000 scenes" in query.bhd_steps(q, ids, cat)["note"]
    few = query.bhd_steps(q, ["a", "b"], cat, 2)
    assert "--select a,b" in few["steps"][2]["command"] and "only the 2 scenes" in few["note"]


def test_a_saved_search_runs_again_through_its_own_tool(monkeypatch):
    from bhoonidhi_api import main, query

    seen: dict = {}

    async def search_catalog(**kwargs):
        seen["agent"] = kwargs
        return {"status": "ok", "scenes": []}

    async def run(q, cat):
        seen["form"] = q
        return {"status": "ok", "scenes": []}

    async def catalogue():
        return []

    monkeypatch.setattr(tools, "search_catalog", search_catalog)
    monkeypatch.setattr(tools, "catalogue", catalogue)
    monkeypatch.setattr(query, "run", run)
    args = {"start_date": "2025-01-01", "end_date": "2025-12-31", "lat": 26.2, "lon": 78.2, "radius_km": 25}
    asyncio.run(main.scenes_rerun(main.RerunBody(tool="search_catalog", arguments=args)))
    assert seen["agent"] == args
    form = {"dates": {"from": "2025-01-01", "to": "2025-12-31"}, "items": [{"satellite": "Sentinel-2B"}]}
    asyncio.run(main.scenes_rerun(main.RerunBody(tool="query_catalog", arguments=form)))
    assert seen["form"] == form


def test_a_saved_search_with_arguments_the_tool_does_not_take_is_refused():
    from fastapi import HTTPException

    from bhoonidhi_api import main

    with pytest.raises(HTTPException) as refused:
        asyncio.run(main.scenes_rerun(main.RerunBody(tool="search_catalog", arguments={"no_such": 1})))
    assert refused.value.status_code == 422
