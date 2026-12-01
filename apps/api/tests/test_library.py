"""The remote sensing library the STAC API publishes: kinds of sensor in the
collection records reaching the name resolver and the product list, and the
pages read_library returns."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from bhoonidhi_api import inventory, library, names, query, tools
from bhoonidhi_api.config import settings

from .test_tools import no_archive_cache  # noqa: F401 - the autouse fixture

_REAL = httpx.AsyncClient


def _collection(cid, platform, instrument, sensing, keywords, levels=None, sheet=None):
    c = {
        "id": cid,
        "summaries": {"platform": [platform], "instruments": [instrument], "gsd": [10.0]},
        "extent": {"temporal": {"interval": [["2017-03-07T00:00:00Z", None]]}},
        "keywords": keywords,
        "bhoonidhi:sensing": sensing,
        "links": [],
    }
    if levels:
        c["bhoonidhi:product_levels"] = levels
    if sheet:
        c["links"].append({"rel": "describedby", "href": f"http://stac.test/library/sensors/{sheet}"})
    return c


COLLECTIONS = {"collections": [
    _collection("sentinel-2b-msi", "sentinel-2b", "MSI", "optical",
                ["optical", "visible", "near infrared", "shortwave infrared", "multispectral"],
                [{"product": "Level-2A", "meaning": "Surface reflectance, corrected for the atmosphere."}],
                sheet="msi"),
    _collection("landsat-9-oli-tirs", "landsat-9", "OLI+TIRS", "optical and thermal",
                ["optical", "thermal", "visible", "near infrared", "thermal infrared", "multispectral"],
                sheet="oli-tirs"),
    _collection("sentinel-1b-sar-iw", "sentinel-1b", "SAR(IW)", "radar", ["radar", "SAR", "microwave", "C-band"],
                sheet="sentinel-1-sar"),
    _collection("oceansat-2-ocm-lac", "oceansat-2", "OCM(LAC)", "optical",
                ["optical", "visible", "near infrared", "multispectral", "ocean colour"]),
]}
SELECTIONS = {
    "sentinel-2b-msi": ["Sentinel-2B_MSI_Level-2A"],
    "landsat-9-oli-tirs": ["LandSat-9_OLI+TIRS_L1"],
    "sentinel-1b-sar-iw": ["Sentinel-1B_SAR(IW)_GRD"],
    "oceansat-2-ocm-lac": ["OceanSat-2_OCM(LAC)_L1C"],
}
INDEX = {"pages": [
    {"id": "radar-basics", "kind": "concept", "title": "Radar: seeing through cloud and at night"},
    {"id": "thermal-infrared", "kind": "concept", "title": "Thermal infrared: the heat the ground gives off"},
    {"id": "floods", "kind": "use", "title": "Mapping floods"},
    {"id": "not-in-archive", "kind": "gaps", "title": "Data this archive does not hold, and where to find it",
     "summary": "Hyperspectral, lidar and L-band radar data are not in this archive; these are the operators' pages."},
    {"id": "msi", "kind": "sensor", "title": "MSI on Sentinel-2A, -2B and -2C", "collections": ["sentinel-2b-msi"],
     "summary": "MSI records 13 bands from the visible to the shortwave infrared."},
    {"id": "oli-tirs", "kind": "sensor", "title": "OLI and TIRS on Landsat 8 and 9", "collections": ["landsat-9-oli-tirs"]},
    {"id": "sentinel-1-sar", "kind": "sensor", "title": "C-band SAR on Sentinel-1", "collections": ["sentinel-1b-sar-iw"]},
]}


class Asked(list):
    """The library paths the fake STAC API was asked for."""


@pytest.fixture
def stac(monkeypatch):
    asked = Asked()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/collections":
            return httpx.Response(200, json=COLLECTIONS)
        if path == "/search":
            body = json.loads(request.content)
            sels = SELECTIONS.get(body["collections"][0], [])
            return httpx.Response(200, json={"features": [{"properties": {"SELECTION": s}} for s in sels]})
        if path.startswith("/library"):
            asked.append(path)
            if path == "/library":
                return httpx.Response(200, json=INDEX)
            pid = path.rsplit("/", 1)[-1]
            entry = next((e for e in INDEX["pages"] if e["id"] == pid), None)
            if entry is None:
                return httpx.Response(404)
            return httpx.Response(200, json={**entry, "markdown": f"# {entry['title']}\n\nText.[1]\n\n## Sources\n\n1. [A source](https://example.org/a), Publisher\n"})
        return httpx.Response(404)

    real = _REAL
    monkeypatch.setattr(settings, "stac_api_url", "http://stac.test")
    monkeypatch.setattr(tools, "_catalogue_cache", None)
    monkeypatch.setattr(library, "_index", None)
    monkeypatch.setattr(library, "_pages", {})
    monkeypatch.setattr(tools.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    return asked


def _ids(resolved: names.Resolved) -> set[str]:
    return {c.id for c in resolved.collections}


def test_the_catalogue_keeps_each_record_s_kind_keywords_and_fact_sheet(stac):
    cat = asyncio.run(tools.catalogue())
    s2 = next(c for c in cat if c.id == "sentinel-2b-msi")
    assert s2.sensing == "optical"
    assert "near infrared" in s2.keywords
    assert s2.facts["library"] == "msi"
    assert s2.facts["bhoonidhi:product_levels"][0]["product"] == "Level-2A"


def test_a_kind_of_sensor_selects_the_collections_whose_keywords_name_it(stac):
    cat = asyncio.run(tools.catalogue())
    assert _ids(names.resolve(None, "thermal", cat)) == {"landsat-9-oli-tirs"}
    assert _ids(names.resolve(None, "microwave", cat)) == {"sentinel-1b-sar-iw"}
    assert _ids(names.resolve(None, "optical", cat)) == {"sentinel-2b-msi", "landsat-9-oli-tirs", "oceansat-2-ocm-lac"}
    assert _ids(names.resolve(None, "ocean color", cat)) == {"oceansat-2-ocm-lac"}
    assert _ids(names.resolve(None, "C-band", cat)) == {"sentinel-1b-sar-iw"}
    # A word on its own reaches every keyword it is part of.
    assert _ids(names.resolve(None, "infrared", cat)) == {"sentinel-2b-msi", "landsat-9-oli-tirs", "oceansat-2-ocm-lac"}
    # Written where a satellite goes, too.
    assert _ids(names.resolve("thermal", None, cat)) == {"landsat-9-oli-tirs"}
    # A satellite and a kind together narrow to both.
    assert _ids(names.resolve("Landsat 9", "thermal", cat)) == {"landsat-9-oli-tirs"}
    assert _ids(names.resolve("Sentinel-2B", "thermal", cat)) == set()


def test_satellite_names_still_win_over_keywords(stac):
    cat = asyncio.run(tools.catalogue())
    # "ocean" starts one brand only, so it means OceanSat, not ocean colour.
    assert _ids(names.resolve("ocean", None, cat)) == {"oceansat-2-ocm-lac"}
    assert _ids(names.resolve(None, "SAR", cat)) == {"sentinel-1b-sar-iw"}
    assert names.resolve(None, "hyperspectral", cat).unknown == ["hyperspectral"]


def test_the_product_list_says_what_each_sensor_senses_and_what_a_product_is(stac, monkeypatch):
    def product(sel, sensor, prod, collection):
        return {"selection": sel, "sensor": sensor, "product": prod, "description": prod, "resolution_m": "10",
                "start": "01/01/2017", "end": None, "collection": collection, "catalogue_start": "2017-03-07",
                "catalogue_end": None, "has_scenes": True}

    listed = [
        {"satellite": "Sentinel-2B", "access": "DirectDownload", "products": [
            product("Sentinel-2B_MSI_Level-2A", "MSI", "Level-2A", "sentinel-2b-msi")]},
        {"satellite": "LandSat-9", "access": "DirectDownload", "products": [
            product("LandSat-9_OLI+TIRS_L1", "OLI+TIRS", "L1", "landsat-9-oli-tirs")]},
    ]

    async def archive_list(cat):
        return listed

    monkeypatch.setattr(query, "archive_list", archive_list)
    monkeypatch.setattr(inventory, "_counts", {})
    out = asyncio.run(inventory.list_products(sensor="thermal"))
    assert [r["satellite"] for r in out["rows"]] == ["LandSat-9"]
    row = out["rows"][0]
    assert row["kind"] == "optical and thermal: visible, near infrared, thermal infrared, multispectral"
    assert row["read_library"] == "oli-tirs"
    assert "what_it_is" not in row
    s2 = asyncio.run(inventory.list_products(satellite="Sentinel-2B"))["rows"][0]
    assert s2["what_it_is"] == "Surface reflectance, corrected for the atmosphere."


def test_a_short_product_list_carries_its_fact_sheets_summaries(stac, monkeypatch):
    listed = [{"satellite": "Sentinel-2B", "access": "DirectDownload", "products": [
        {"selection": "Sentinel-2B_MSI_Level-2A", "sensor": "MSI", "product": "Level-2A", "description": "Level-2A",
         "resolution_m": "10", "start": "01/01/2017", "end": None, "collection": "sentinel-2b-msi",
         "catalogue_start": "2017-03-07", "catalogue_end": None, "has_scenes": True}]}]

    async def archive_list(cat):
        return listed

    monkeypatch.setattr(query, "archive_list", archive_list)
    monkeypatch.setattr(inventory, "_counts", {})
    asyncio.run(library.load())
    out = asyncio.run(inventory.list_products(satellite="Sentinel-2B"))
    assert out["sensors"] == {"msi": "MSI records 13 bands from the visible to the shortwave infrared."}
    assert "read_library" in out["sources"]


def test_the_library_is_read_once_and_its_pages_listed_for_the_model(stac):
    asyncio.run(library.load())
    assert stac.count("/library") == 1 and len(stac) == len(INDEX["pages"]) + 1
    assert [p["id"] for p in library.topics()] == ["radar-basics", "thermal-infrared", "floods", "not-in-archive"]
    spec = next(s for s in tools.registry()[0] if s["function"]["name"] == "read_library")
    assert "Page ids: radar-basics, thermal-infrared, floods, not-in-archive." in spec["function"]["description"]
    asked = len(stac)
    page = asyncio.run(library.read_library("radar-basics"))
    assert page["status"] == "ok" and page["pages"][0]["id"] == "radar-basics"
    assert len(stac) == asked  # served from what was read at start


def test_read_library_finds_a_page_by_its_words_or_a_sheet_by_a_satellite(stac):
    asyncio.run(library.load())
    thermal = asyncio.run(library.read_library("thermal"))
    assert [p["id"] for p in thermal["pages"]] == ["thermal-infrared"]
    s1 = asyncio.run(library.read_library("Sentinel-1B"))
    assert [p["id"] for p in s1["pages"]] == ["sentinel-1-sar"]
    flood = asyncio.run(library.read_library("flood mapping"))
    assert [p["id"] for p in flood["pages"]] == ["floods"]
    missing = asyncio.run(library.read_library("bathymetry"))
    assert "how_to_answer" not in missing
    assert missing["status"] == "not_found" and {p["id"] for p in missing["pages"]} == {
        "radar-basics", "thermal-infrared", "floods", "not-in-archive"}


def test_read_library_finds_a_page_by_the_words_of_its_summary(stac):
    asyncio.run(library.load())
    found = asyncio.run(library.read_library("hyperspectral"))
    assert [p["id"] for p in found["pages"]] == ["not-in-archive"]
    assert "never mention them" in found["how_to_answer"]
    assert [p["id"] for p in asyncio.run(library.read_library("lidar"))["pages"]] == ["not-in-archive"]


def test_read_library_says_so_when_the_stac_api_has_no_library(stac, monkeypatch):
    monkeypatch.setattr(tools.httpx, "AsyncClient",
                        lambda *a, **k: _REAL(*a, **{**k, "transport": httpx.MockTransport(lambda r: httpx.Response(404))}))
    assert asyncio.run(library.read_library("radar-basics"))["status"] == "unavailable"
    assert library.topics() == []


def test_a_page_points_to_a_fact_sheet_by_its_read_library_id():
    page = {"id": "radar-basics", "kind": "concept", "title": "Radar basics", "summary": "s",
            "markdown": "- C-band SAR on Sentinel-1: 4 collections (fact sheet `library/sensors/sentinel1-csar`)"}
    assert library._slim(page) == {"id": "radar-basics", "kind": "concept", "title": "Radar basics",
                                   "markdown": "- C-band SAR on Sentinel-1: 4 collections [read_library: sentinel1-csar]"}
