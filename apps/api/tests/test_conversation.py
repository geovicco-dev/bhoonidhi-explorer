"""Talking before the map: the count that fetches no scenes, the product list,
the Show on map turn, and older tool names in saved conversations."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from bhoonidhi_api import agent, inventory, main, query, sessions, tools
from bhoonidhi_api.config import settings

from .test_tools import COLLECTIONS, _fake, no_archive_cache  # noqa: F401 - the autouse fixture


class Counted(list):
    """The /aggregate bodies a counting-only STAC API received; `answer`
    holds what it answers to the main count."""

    answer: dict


def _count_answer(total: int, periods: list[tuple[str, int]]) -> dict:
    return {"aggregations": [
        {"name": "total_count", "value": total},
        {"name": "datetime_min", "value": "2024-01-04T00:00:00Z"},
        {"name": "datetime_max", "value": "2024-12-28T00:00:00Z"},
        {"name": "datetime_frequency", "buckets": [{"key": k, "frequency": n} for k, n in periods]},
        {"name": "collection_frequency", "buckets": [{"key": "sentinel-2b-msi", "frequency": total}]},
        {"name": "platform_selection_datetime_frequency", "buckets": [{"key": "sen2b", "frequency": total, "buckets": [
            {"key": "Sentinel-2B_MSI_Level-2A", "frequency": total - 10, "buckets": []},
            {"key": "Sentinel-2B_MSI_Level-1C", "frequency": 10, "buckets": []},
        ]}]},
    ]}


@pytest.fixture
def counted(monkeypatch):
    """A loaded catalogue, then a STAC API that only counts: any /search
    fails the test. Returns the /aggregate bodies it received."""
    _fake(monkeypatch)
    asyncio.run(tools.catalogue())
    bodies = Counted()
    bodies.answer = _count_answer(120, [("2024-01-01T00:00:00Z", 70), ("2024-02-01T00:00:00Z", 50)])

    async def stac(method, path, json=None, timeout=60):
        assert path == "/aggregate", f"a count must not fetch scenes ({path})"
        assert json is not None
        bodies.append(json)
        if json["aggregations"] == ["total_count"]:
            clause = json["filter"]
            if clause["op"] == "and":
                clause = clause["args"][-1]
            value = clause["args"][1]
            return {"aggregations": [{"name": "total_count", "value": {"direct_available": 20,
                                                                       "direct_unavailable": 100}.get(value, 0)}]}
        return bodies.answer

    monkeypatch.setattr(tools, "_stac", stac)
    return bodies


def test_a_count_fetches_no_scenes_and_splits_what_it_counts(counted):
    out = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["status"] == "ok" and "scenes" not in out
    main_count = counted[0]
    assert main_count["bbox"] == [1, 1, 2, 2] and main_count["collections"] == ["sentinel-2b-msi"]
    assert main_count["datetime"] == "2024-01-01T00:00:00Z/2024-12-31T23:59:59Z"
    assert main_count["datetime_frequency_interval"] == "month"
    assert out["count"] == 120
    assert out["oldest"] == "04-Jan-2024" and out["newest"] == "28-Dec-2024"
    assert out["by_satellite"] == {"Sentinel-2B MSI": 120}
    assert out["by_product"] == {"Sentinel-2B MSI Level-2A": 110, "Sentinel-2B MSI Level-1C": 10}
    assert out["by_month"] == {"2024-01": 70, "2024-02": 50}
    # One more count per availability, of the same search.
    assert out["availability"] == {"Ready": 20, "Archived": 100}
    assert len(counted) == 5
    assert "show_scenes with the same arguments" in out["hint"]


def test_a_count_over_more_than_two_years_is_split_by_year(counted):
    counted.answer = _count_answer(300, [("2021-01-01T00:00:00Z", 100), ("2024-01-01T00:00:00Z", 200)])
    out = asyncio.run(tools.count_scenes("2021-01-01", "2024-12-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert counted[0]["datetime_frequency_interval"] == "year"
    assert out["by_year"] == {"2021": 100, "2024": 200} and "by_month" not in out


def test_a_count_over_several_satellites_totals_each_level_across_them(counted):
    counted.answer = {"aggregations": [
        {"name": "total_count", "value": 45},
        {"name": "collection_frequency", "buckets": [
            {"key": "resourcesat-2-liss4-mx23", "frequency": 30},
            {"key": "resourcesat-2a-liss4-mx23", "frequency": 15},
        ]},
        {"name": "platform_selection_datetime_frequency", "buckets": [
            {"key": "irs-r2", "frequency": 30, "buckets": [{"key": "ResourceSat-2_LISS4(MX23)_L2", "frequency": 30}]},
            {"key": "irs-r2a", "frequency": 15, "buckets": [{"key": "ResourceSat-2A_LISS4(MX23)_L2", "frequency": 15}]},
        ]},
    ]}
    one = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2, sensor="LISS-4"))
    # One level only: by_product already says it.
    assert "by_level" not in one
    counted.answer["aggregations"][2]["buckets"][0]["buckets"].append(
        {"key": "ResourceSat-2_LISS4(MX23)_L1", "frequency": 4})
    two = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2, sensor="LISS-4"))
    assert two["by_level"] == {"L2": 45, "L1": 4}


def test_a_count_with_an_availability_counts_only_that(counted):
    out = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2, satellite="Sentinel-2B",
                                         availability="Ready"))
    assert len(counted) == 1 and "availability" not in out
    assert out["searched"]["availability"] == "Ready"


def test_a_count_that_finds_nothing_gives_the_reason(monkeypatch):
    # Sentinel-2B here ends in 2019, standing in for Sentinel-1B's 2021.
    monkeypatch.setitem(COLLECTIONS, "collections", [
        {**c, "extent": {"temporal": {"interval": [["2017-03-07T00:00:00Z", "2019-12-31T00:00:00Z"]]}}}
        if c["id"] == "sentinel-2b-msi" else c
        for c in COLLECTIONS["collections"]
    ])
    _fake(monkeypatch, features=[])
    asyncio.run(tools.catalogue())

    async def stac(method, path, json=None, timeout=60):
        return {"aggregations": [{"name": "total_count", "value": 0}]}

    monkeypatch.setattr(tools, "_stac", stac)
    out = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2, satellite="Sentinel-2B"))
    assert out["count"] == 0 and "hint" in out
    assert any("2019" in reason for reason in out["why_empty"])


def test_a_count_the_stac_api_cannot_make_pushes_back(counted, monkeypatch):
    async def stac(method, path, json=None, timeout=60):
        request = httpx.Request("POST", "http://stac.test/aggregate")
        raise httpx.HTTPStatusError("too long", request=request, response=httpx.Response(400, request=request))

    monkeypatch.setattr(tools, "_stac", stac)
    out = asyncio.run(tools.count_scenes("2024-01-01", "2024-12-31", 1, 1, 2, 2))
    assert out["status"] == "too_broad" and "Name a satellite or a sensor" in out["error"]


def test_a_count_of_every_satellite_over_india_is_refused_like_a_search(counted):
    out = asyncio.run(tools.count_scenes("1990-01-01", "2024-12-31", 68.0, 6.0, 97.5, 37.5))
    assert out["status"] == "too_broad" and counted == []


# --- the product list ---------------------------------------------------------


def _product(selection, sensor, product, resolution, collection=None, has_scenes=True):
    return {"selection": selection, "sensor": sensor, "product": product, "description": product,
            "resolution_m": resolution, "start": "01/01/2017", "end": None, "collection": collection,
            "catalogue_start": "2017-03-07" if collection else None, "catalogue_end": None, "has_scenes": has_scenes}


LISTED = [
    {"satellite": "Sentinel-2B", "access": "DirectDownload", "products": [
        _product("Sentinel-2B_MSI_Level-1C", "MSI", "Level-1C", "10", "sentinel-2b-msi"),
        _product("Sentinel-2B_MSI_Level-2A", "MSI", "Level-2A", "10", "sentinel-2b-msi"),
    ]},
    {"satellite": "ResourceSat-2A", "access": "OnOrder", "products": [
        _product("ResourceSat-2A_LISS4(MX23)_L2", "LISS4(MX23)", "L2", "5.8", "resourcesat-2a-liss4-mx23"),
        _product("ResourceSat-2A_AWIFS_1x1deg-tiles", "AWIFS", "1x1deg-tiles", "56", "resourcesat-2a-awifs"),
    ]},
    {"satellite": "CartoSat-3", "access": "Priced", "products": [
        _product("CartoSat-3_PAN(SPOT)", "PAN(SPOT)", None, "0.28", has_scenes=False),
    ]},
]


@pytest.fixture
def listed(monkeypatch):
    _fake(monkeypatch)
    async def archive_list(cat):
        return LISTED

    monkeypatch.setattr(query, "archive_list", archive_list)
    monkeypatch.setattr(inventory, "_counts", {("sentinel-2b-msi", "Sentinel-2B_MSI_Level-2A"): 4321})
    monkeypatch.setattr(inventory, "_counted_at", 1_764_000_000.0)


def test_the_product_list_finds_what_is_finer_than_a_resolution(listed):
    out = asyncio.run(inventory.list_products(max_resolution_m=6))
    assert out["status"] == "ok"
    assert [(r["satellite"], r["sensor"], r["resolution_m"]) for r in out["rows"]] == [
        ("CartoSat-3", "PAN(SPOT)", 0.28), ("ResourceSat-2A", "LISS4(MX23)", 5.8)]
    # A product the explorer has no scenes of says so.
    assert out["rows"][0]["in_explorer"] is False and out["rows"][1]["in_explorer"] is True
    # "...and filter" in the same message: the list says how to put those scenes on the map.
    assert "show_scenes now, in this turn, with no satellite, no sensor, max_resolution_m 6," in out["next"]
    carto = asyncio.run(inventory.list_products(satellite="CartoSat-3", max_resolution_m=1))
    assert "with satellite 'CartoSat-3', no sensor, max_resolution_m 1," in carto["next"]


def test_the_product_list_matches_product_words_access_and_names(listed):
    tiles = asyncio.run(inventory.list_products(product="1x1 deg tiles"))
    assert [r["product"] for r in tiles["rows"]] == ["1x1deg-tiles"]
    free = asyncio.run(inventory.list_products(access="free"))
    assert {r["satellite"] for r in free["rows"]} == {"Sentinel-2B"}
    level = asyncio.run(inventory.list_products(satellite="Sentinel-2B", product="L2A"))
    assert [(r["product"], r["scenes"]) for r in level["rows"]] == [("Level-2A", 4321)]
    # A satellite in the portal's list with no scenes in the catalogue.
    carto = asyncio.run(inventory.list_products(satellite="cartosat-3"))
    assert [r["satellite"] for r in carto["rows"]] == ["CartoSat-3"]
    assert asyncio.run(inventory.list_products(access="sideways"))["status"] == "invalid_request"


def test_a_long_product_list_with_nothing_named_comes_by_satellite(listed, monkeypatch):
    many = [{"satellite": f"Sat-{i}", "access": "Priced", "products": [_product(f"Sat-{i}_X", "X", None, "5")]}
            for i in range(inventory._LIST_UP_TO + 1)]

    async def archive_list(cat):
        return many

    monkeypatch.setattr(query, "archive_list", archive_list)
    out = asyncio.run(inventory.list_products())
    assert "rows" not in out and len(out["satellites"]) == len(many)
    assert out["satellites"][0] == {"satellite": "Sat-0", "sensors": ["X"], "finest_m": 5.0, "products": 1,
                                    "scenes": 0, "access": "Priced"}


def test_the_archive_count_reads_each_collection_per_product(monkeypatch):
    _fake(monkeypatch)
    asyncio.run(tools.catalogue())
    asked: list[list[str]] = []

    async def stac(method, path, json=None, timeout=60):
        assert json is not None
        asked.append(json["collections"])
        product = f"{json['collections'][0]}_P"
        # The same product under two platforms, as CartoSat-2S's are.
        return {"aggregations": [{"name": "platform_selection_datetime_frequency", "buckets": [
            {"key": "x", "frequency": 7, "buckets": [{"key": product, "frequency": 7}]},
            {"key": "y", "frequency": 3, "buckets": [{"key": product, "frequency": 3}]},
        ]}]}

    monkeypatch.setattr(tools, "_stac", stac)
    monkeypatch.setattr(inventory, "_counts", {})
    asyncio.run(inventory.count_archive())
    assert sorted(c for (c,) in asked) == sorted(c.id for c in asyncio.run(tools.catalogue()))
    assert inventory._counts[("sentinel-2b-msi", "sentinel-2b-msi_P")] == 10
    assert inventory._counted_at is not None


# --- older tool names, and the Show on map turn -------------------------------


def test_saved_turns_reach_the_model_under_the_tools_names_now():
    history = [
        {"role": "user", "content": "LISS-4 over Delhi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "search_catalog", "arguments": "{}"}},
            {"id": "2", "type": "function", "function": {"name": "resolve_location", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "1", "content": "{}"},
    ]
    out = agent.renamed(history)
    assert [c["function"]["name"] for c in out[1]["tool_calls"]] == ["show_scenes", "resolve_location"]
    assert history[1]["tool_calls"][0]["function"]["name"] == "search_catalog"


def test_the_show_on_map_turn_puts_the_counted_search_on_the_map(tmp_path, monkeypatch):
    _fake(monkeypatch)
    monkeypatch.setattr(settings, "sessions_db", str(tmp_path / "s.db"))
    sessions.init()
    cid = sessions.create("me")
    args = {"start_date": "2024-01-01", "end_date": "2024-01-31", "minx": 1, "miny": 1, "maxx": 2, "maxy": 2,
            "satellite": "Sentinel-2B"}
    out = asyncio.run(main.show_turn(cid, main.ShowTurn(arguments=args), "me"))
    assert out["prompt"] == main.SHOW_PROMPT
    call, result, answer = out["events"]
    assert call == {"type": "tool_call", "name": "show_scenes", "arguments": args}
    assert result["name"] == "show_scenes" and result["result"]["scenes"]
    assert answer["type"] == "answer"
    # The turn is saved, and the model remembers what went on the map.
    conv = sessions.get(cid, "me")
    assert [t["prompt"] for t in conv["turns"]] == [main.SHOW_PROMPT]
    _, history = sessions.begin_turn(cid, "me", None)
    assert "Show on map" in history[-1]["content"] and json.dumps(args) in history[-1]["content"]
