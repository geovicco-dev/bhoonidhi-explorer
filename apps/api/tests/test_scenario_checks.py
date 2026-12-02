"""The scenario checks, on answers and searches models really gave (Nov 2026
runs) and on the right answers the tool now makes possible."""
from __future__ import annotations

import pytest

from scenarios.checks import (
    Run,
    TurnRun,
    _searched_near,
    filler_in,
    gsd_at_most,
    kept_off_map,
    months,
    numbers_its_sources,
    plain_voice,
    put_on_map,
    pushed_back,
    searched_every_satellite,
    searched_with_no_area,
    start_year_said,
    years,
)


@pytest.mark.parametrize("answer", [
    # Gemma, 5 of 5 runs.
    "LISS-3 imagery for Punjab goes back to 1997, based on the availability of the IRS-1C satellite.",
    # What the oldest-match lookup lets a model say, in the tool's own date form.
    "LISS-3 over Punjab goes back to 03-Jan-1997. The oldest scene that matches is from 03-Jan-1997.",
    # The window may be mentioned too, after the start.
    "The archive goes back to January 1997. Only the newest 1,000 are shown, back to June 2025.",
    "LISS-3 scenes over Punjab have been collected since **1997**.",
])
def test_an_answer_that_leads_with_the_real_start_passes(answer):
    assert start_year_said(answer, "1997") is None


@pytest.mark.parametrize(("answer", "why"), [
    # Haiku 5.5: the year appears, but denied. The old check passed these.
    ("Over Punjab, the catalogue's LISS-3 holdings start in June 2025, not 1997. "
     "The search covered 1997-01-01 to 2026-11-11.", "do not go back to 1997"),
    ("Over Punjab, the catalogue's LISS-3 holdings start on 13 June 2025, not in 1997.", "do not go back to 1997"),
    # Haiku 5.5: a later start, with 1997 elsewhere. The old check passed this.
    ("**Short answer:** LISS-3 over Punjab goes back to at least **February 2006** in the catalogue. "
     "The 1997-2005 IRS-1C/1D scenes that the catalogue lists for LISS-3 did not appear.", "start as 2006"),
    ("LISS-3 imagery over Punjab in the catalogue goes back only to **13 June 2025**, not to 1990. "
     "I searched 1990 to today.", "start as 2025"),
    # A satellite's own start year later on does not rescue a wrong start.
    ("Over Punjab the scenes start in June 2025. IRS-1C began in 1997.", "start as 2025"),
    # The search window is not the archive's start.
    ("I searched from 1997 to today, and the earliest scene is from 13 June 2025.", "start as 2025"),
    ("There are over 1,000 LISS-3 scenes over Punjab.", "no year"),
])
def test_an_answer_that_gives_another_start_fails(answer, why):
    verdict = start_year_said(answer, "1997")
    assert verdict is not None and why in verdict


DELHI_POINT = (77.209, 28.6139)


@pytest.mark.parametrize(("args", "covered"), [
    # Haiku, 12 Nov: a 30 km circle centred 5.8 km from the point.
    ({"lat": 28.6664535, "lon": 77.2169781, "radius_km": 30}, True),
    # Gemma: the place's box from resolve_location.
    ({"minx": 76.8388351, "miny": 28.4046285, "maxx": 77.3453379, "maxy": 28.8834464}, True),
    # Haiku with strict tools: no area at all, so all of India.
    ({"start_date": "2026-08-01", "end_date": "2026-08-31", "satellite": "Sentinel-2"}, False),
    # A circle over Agra does not cover Delhi.
    ({"lat": 27.1767, "lon": 78.0081, "radius_km": 30}, False),
])
def test_a_search_covers_the_named_place_only_when_its_area_holds_it(args, covered):
    assert _searched_near(args, *DELHI_POINT) is covered


def _run(*searches: tuple[dict, dict], answer: str = "") -> Run:
    events: list[dict] = []
    for args, result in searches:
        events += [{"type": "tool_call", "name": "search_catalog", "arguments": args},
                   {"type": "tool_result", "name": "search_catalog", "result": result}]
    events.append({"type": "answer", "text": answer})
    return Run(turns=[TurnRun(prompt="q", events=events)])


CIRCLE = {"lat": 16.52, "lon": 80.67, "radius_km": 10, "start_date": "2017-01-01", "end_date": "2017-12-31"}


def test_every_satellite_passes_only_when_the_tool_ran_it():
    assert searched_every_satellite()(_run((CIRCLE, {"status": "ok", "count": 1310}))) is None
    refused = searched_every_satellite()(_run((CIRCLE, {"status": "too_broad"})))
    assert refused is not None and "refused" in refused
    named = searched_every_satellite()(_run(({**CIRCLE, "sensor": "AWiFS"}, {"status": "ok"})))
    assert named is not None and "named a satellite or sensor" in named
    assert searched_every_satellite()(_run()) == "no catalogue search ran"


def test_no_area_passes_only_for_a_search_without_one():
    everywhere = {"sensor": "AWiFS", "start_date": "2017-01-01", "end_date": "2017-12-31"}
    assert searched_with_no_area()(_run((everywhere, {"status": "ok"}))) is None
    assert searched_with_no_area()(_run((CIRCLE, {"status": "ok"}))) == "every search was given an area"


def test_a_pushback_is_no_search_or_one_the_tool_refused():
    assert pushed_back()(_run(answer="Name a satellite.")) is None
    assert pushed_back()(_run(({}, {"status": "too_broad"}))) is None
    ran = pushed_back()(_run(({}, {"status": "ok", "count": 50194})))
    assert ran == "a search ran and found 50194 scenes"


def _turn(tool: str, args: dict, result: dict, prompt: str = "q") -> TurnRun:
    return TurnRun(prompt=prompt, events=[
        {"type": "tool_call", "name": tool, "arguments": args},
        {"type": "tool_result", "name": tool, "result": result},
        {"type": "answer", "text": "a"},
    ])


SCENE = {"id": "x", "date_of_pass": "2023-03-01", "gsd_m": 5.8}


def _answered(text: str) -> Run:
    return Run(turns=[TurnRun(prompt="q", events=[{"type": "answer", "text": text}])])


def test_a_sourced_answer_must_number_a_source_in_its_text():
    listed = "\n\nSources:\n1. [S1 Products | SentiWiki](https://e.example/s1), ESA"
    # Haiku 5.5 on 0.4.1: the sources list alone.
    bare = "GRD stands for Ground Range Detected. It keeps only the strength of the signal."
    assert numbers_its_sources()(_answered(bare + listed)) == (
        "the answer lists its sources but numbers none of them in its text")
    numbered = "GRD stands for Ground Range Detected[1](https://e.example/s1)."
    assert numbers_its_sources()(_answered(numbered + listed)) is None
    # An answer with no sources list is left to the other checks.
    assert numbers_its_sources()(_answered(bare)) is None


def test_a_count_keeps_the_map_alone_and_a_show_puts_scenes_on_it():
    count = _turn("count_scenes", CIRCLE, {"status": "ok", "count": 12, "by_month": {"2017-03": 12}})
    show = _turn("show_scenes", CIRCLE, {"status": "ok", "count": 1, "scenes": [SCENE]}, prompt="show them")
    run = Run(turns=[count, show])
    assert kept_off_map(turn=0)(run) is None and put_on_map()(run) is None
    assert kept_off_map()(run) == "1 scenes went on the map for 'show them'"
    assert put_on_map()(Run(turns=[count])) == "nothing went on the map (count_scenes)"
    # A saved turn from before the rename puts scenes on the map too.
    old = _turn("search_catalog", CIRCLE, {"status": "ok", "count": 1, "scenes": [SCENE]})
    assert put_on_map()(Run(turns=[old])) is None


def test_the_date_and_resolution_checks_read_a_count_by_its_numbers():
    by_month = Run(turns=[_turn("count_scenes", CIRCLE, {"status": "ok", "by_month": {"2017-05": 3, "2017-06": 2}})])
    assert months(5, 6)(by_month) is None
    assert months(5)(by_month) == "the count holds scenes from Jun, outside May"
    assert years(2017, 2017)(by_month) is None and years(2018, 2020)(by_month) is not None
    # By year, only date windows can show the months searched.
    windows = {**CIRCLE, "date_windows": [{"start_date": "2016-05-01", "end_date": "2016-05-31"},
                                          {"start_date": "2017-05-01", "end_date": "2017-05-31"}]}
    by_year = Run(turns=[_turn("count_scenes", windows, {"status": "ok", "by_year": {"2016": 4, "2017": 3}})])
    assert months(5)(by_year) is None
    whole = Run(turns=[_turn("count_scenes", CIRCLE, {"status": "ok", "by_year": {"2017": 9}})])
    assert months(5)(whole) == "the count spans whole years, not only May"
    assert gsd_at_most(5.0)(whole) == "the count had no limit at 5.0 m (max_resolution_m None)"
    fine = Run(turns=[_turn("count_scenes", {**CIRCLE, "max_resolution_m": 5}, {"status": "ok"})])
    assert gsd_at_most(5.0)(fine) is None


# Answers from his own test conversation of 29 Nov 2026, and the same facts
# written plainly.
def test_the_voice_check_catches_the_filler_he_flagged():
    flagged = {
        "Sentinel-1C has no SLC scenes over the Shimla area. The search returned zero results and no reason was given.":
            "talk about the tools",
        "I searched the Shimla area as a box. I can run the search again for a different area.": "an offer to do more",
        "Tell me if you want a narrower area or date range, or if you want the download commands.": "an offer to do more",
        "**Availability:** all 128 are Ready, so they download now.": "a bold label",
        "If you want, I can search a wider area or the GRD product for Sentinel-1C.": "an offer to do more",
    }
    for text, kind in flagged.items():
        assert any(h.startswith(kind) for h in filler_in(text)), text
    plain = ("Sentinel-1C has no SLC scenes over Shimla in 2026. It has 11 SLC scenes from this year, the "
             "newest on 6 November, all outside this area. The 128 Sentinel-1A and Sentinel-1D scenes are on the map.")
    assert filler_in(plain) == []
    run = Run(turns=[TurnRun(prompt="q", events=[{"type": "answer", "text": plain}]),
                     TurnRun(prompt="q", events=[{"type": "answer", "text": "Let me know if you need more."}])])
    assert plain_voice()(run) == "turn 1 answer has an offer to do more ('Let me know')"
