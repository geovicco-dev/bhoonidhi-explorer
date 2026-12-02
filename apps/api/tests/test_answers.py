"""The agent's answers after the tools have given the facts, as the user sees
them (agent.tidy_answer): no closing offer, no bold, links only to addresses
the conversation gave, and numbered citations. Most answers are real ones
from the live model."""
from __future__ import annotations

from bhoonidhi_api import library
from bhoonidhi_api.agent import given_urls, tidy_answer, without_offers


def test_a_closing_offer_sentence_goes():
    text = ("No. Nothing in the catalogue covers the area on the map on 28 November 2026. The catalogue's "
            "latest scenes run only to about 22 November. Try again in a few days, or I can check an earlier "
            "window over the same area.")
    assert without_offers(text) == ("No. Nothing in the catalogue covers the area on the map on 28 November 2026. "
                                    "The catalogue's latest scenes run only to about 22 November.")


def test_a_closing_offer_paragraph_goes_and_the_facts_stay():
    text = ("Sentinel-1C has no SLC scenes over the area on the map in 2026. The catalogue holds 11 Sentinel-1C "
            "SLC scenes for 2026, but none of them cover Shimla's area.\n\n"
            "I can search Sentinel-1C over a wider area or a different place if you want to see where those "
            "scenes are.")
    assert without_offers(text) == ("Sentinel-1C has no SLC scenes over the area on the map in 2026. The "
                                    "catalogue holds 11 Sentinel-1C SLC scenes for 2026, but none of them "
                                    "cover Shimla's area.")


def test_a_question_after_a_list_goes_and_the_list_stays():
    text = ("That search is too broad to run.\n\nYou can narrow it in any of these ways:\n"
            "- Name a satellite.\n- Pick a smaller area.\n\nWhich of these would you like?")
    assert without_offers(text) == ("That search is too broad to run.\n\nYou can narrow it in any of these ways:\n"
                                    "- Name a satellite.\n- Pick a smaller area.")


def test_an_answer_with_no_offer_is_unchanged():
    text = ("Yes, 71 Sentinel-2 scenes over Delhi in August 2026: 32 from Sentinel-2C, 24 from Sentinel-2B "
            "and 15 from Sentinel-2A.\n\n- Ready: 71")
    assert without_offers(text) == text


def test_an_answer_that_is_only_an_offer_is_kept():
    text = "Would you like me to count Sentinel-1C over a wider area?"
    assert without_offers(text) == text


def test_a_sentence_saying_nothing_went_on_the_map_goes():
    text = ("No, the archive holds no hyperspectral products at all, so there is no hyperspectral data for "
            "Gujarat or anywhere else. Nothing was put on the map.")
    assert without_offers(text) == ("No, the archive holds no hyperspectral products at all, so there is no "
                                    "hyperspectral data for Gujarat or anywhere else.")


def test_a_map_remark_inside_the_answer_goes_and_the_rest_stays():
    text = ("There are 12 Sentinel-1 scenes over Assam in July 2025. Nothing has been put on the map.\n\n"
            "- Sentinel-1A: 7\n- Sentinel-1C: 5")
    assert without_offers(text) == ("There are 12 Sentinel-1 scenes over Assam in July 2025.\n\n"
                                    "- Sentinel-1A: 7\n- Sentinel-1C: 5")


def test_a_sources_line_with_no_web_link_goes():
    text = ("There are 413 radar scenes over Assam in July 2025.\n\n"
            "Sources: the archive's radar and SAR product catalogue, as returned by the search.")
    assert tidy_answer(text) == "There are 413 radar scenes over Assam in July 2025."


def test_an_offer_before_the_sources_goes_and_the_sources_stay():
    text = ("Radar is the usual choice for monsoon floods.\n\n"
            "I can count the available scenes for a monsoon period and place, if you name an area and dates.\n\n"
            "Sources:\n- [Mapping floods](https://un-spider.org/flood), UN-SPIDER")
    assert tidy_answer(text) == ("Radar is the usual choice for monsoon floods.\n\n"
                                 "Sources:\n1. [Mapping floods](https://un-spider.org/flood), UN-SPIDER")


def test_a_source_that_links_no_web_page_goes_and_the_others_stay():
    text = ("NISAR's L-band data is at NASA's Alaska Satellite Facility.\n\n"
            "Sources:\n- [NISAR at ASF](https://asf.alaska.edu/datasets/daac/nisar/)\n"
            "- [Data this archive does not hold](not-in-archive)")
    assert tidy_answer(text) == ("NISAR's L-band data is at NASA's Alaska Satellite Facility.\n\n"
                                 "Sources:\n1. [NISAR at ASF](https://asf.alaska.edu/datasets/daac/nisar/)")


def test_bold_goes_outside_code():
    text = "**Optical missions** (sunlight):\n- Sentinel-2\n\n```\nbhd search --glob '**/*.zip'\n```"
    assert tidy_answer(text) == "Optical missions (sunlight):\n- Sentinel-2\n\n```\nbhd search --glob '**/*.zip'\n```"


def test_an_answer_without_sources_is_cleaned_as_before():
    text = "There are 12 Sentinel-1 scenes over Assam in July 2025. Want me to put them on the map?"
    assert tidy_answer(text) == without_offers(text) == "There are 12 Sentinel-1 scenes over Assam in July 2025."


def test_links_to_addresses_the_conversation_never_gave_lose_their_link():
    given = given_urls([
        {"role": "system", "content": "You answer questions about the archive."},
        {"role": "tool", "content": '{"pages": [{"markdown": "1. [Radar basics](https://nrcan.example/radar), NRCan"}]}'},
        {"role": "assistant", "content": "See [made up](https://made.up/page)."},
    ])
    assert given == {"https://nrcan.example/radar"}
    text = ("There are 413 radar scenes over Assam.\n\n"
            "Sources: [Radar basics](https://bhoonidhi.nrsc.gov.in), [Radar bands](https://bhoonidhi.nrsc.gov.in)")
    assert tidy_answer(text, given) == "There are 413 radar scenes over Assam."
    text = ("Radar sees through cloud.\n\nSources:\n- [Radar basics](https://nrcan.example/radar), NRCan\n"
            "- [Bhoonidhi](https://bhoonidhi.nrsc.gov.in)")
    assert tidy_answer(text, given) == ("Radar sees through cloud.\n\n"
                                        "Sources:\n1. [Radar basics](https://nrcan.example/radar), NRCan")


def test_sources_linked_in_brackets_become_numbers_and_the_list_is_numbered_to_match():
    text = ("Radar sends its own microwaves ([NASA Earthdata](https://n.example/sar); "
            "[SAR Handbook](https://h.example/ch2)). Sentinel-1 carries a C-band radar ([ESA](https://e.example/s1)).\n\n"
            "Sources:\n- [SAR Handbook](https://h.example/ch2), NASA SERVIR\n"
            "- [Synthetic Aperture Radar](https://n.example/sar), NASA Earthdata\n"
            "- [S1 Mission](https://e.example/s1), ESA")
    assert tidy_answer(text) == (
        "Radar sends its own microwaves[1](https://n.example/sar)[2](https://h.example/ch2). "
        "Sentinel-1 carries a C-band radar[3](https://e.example/s1).\n\n"
        "Sources:\n1. [Synthetic Aperture Radar](https://n.example/sar), NASA Earthdata\n"
        "2. [SAR Handbook](https://h.example/ch2), NASA SERVIR\n"
        "3. [S1 Mission](https://e.example/s1), ESA")


def test_a_source_linked_in_a_sentence_keeps_its_words_and_other_links_stay():
    text = ("Check the [Resourcesat-2 handbook](https://r.example/r2) from NRSC, or order on the "
            "[Bhoonidhi portal](https://bhoonidhi.nrsc.gov.in).\n\n"
            "Sources:\n- [Resourcesat-2 handbook](https://r.example/r2), NRSC")
    assert tidy_answer(text) == (
        "Check the Resourcesat-2 handbook[1](https://r.example/r2) from NRSC, or order on the "
        "[Bhoonidhi portal](https://bhoonidhi.nrsc.gov.in).\n\n"
        "Sources:\n1. [Resourcesat-2 handbook](https://r.example/r2), NRSC")


def test_the_models_own_numbers_follow_the_order_the_sources_are_cited_in():
    text = ("KOMPSAT-3's colour bands are 2.8 m [2]. The archive lists 0.55 m [1, 2].\n\n"
            "Sources:\n1. [KARI page](https://k.example/a)\n2. [Lee and Oh](https://l.example/b)")
    assert tidy_answer(text) == (
        "KOMPSAT-3's colour bands are 2.8 m[1](https://l.example/b). "
        "The archive lists 0.55 m[2](https://k.example/a)[1](https://l.example/b).\n\n"
        "Sources:\n1. [Lee and Oh](https://l.example/b)\n2. [KARI page](https://k.example/a)")


def test_a_pointer_to_a_library_page_never_reaches_the_user():
    text = ("Sentinel-1 is held as 4 collections from 2019 to today. [read_library: sentinel1-csar]\n\n"
            "Radar sees through cloud [1].\n\nSources:\n1. [S1 Mission](https://e.example/s1)")
    assert tidy_answer(text) == (
        "Sentinel-1 is held as 4 collections from 2019 to today.\n\n"
        "Radar sees through cloud[1](https://e.example/s1).\n\n"
        "Sources:\n1. [S1 Mission](https://e.example/s1)")


def test_a_number_with_no_source_in_the_list_is_dropped():
    text = ("Sentinel-1 is a C-band radar [1]. The archive lists it at 20 m [2]. Both hold [1, 3].\n\n"
            "Sources:\n1. [S1 Mission](https://e.example/s1)")
    assert tidy_answer(text) == (
        "Sentinel-1 is a C-band radar[1](https://e.example/s1). The archive lists it at 20 m. "
        "Both hold[1](https://e.example/s1).\n\n"
        "Sources:\n1. [S1 Mission](https://e.example/s1)")


def test_a_cited_source_with_no_sources_list_gets_one():
    assert tidy_answer("It works at night too! ([NASA](https://n.example/sar))") == (
        "It works at night too! [1](https://n.example/sar)\n\nSources:\n1. [NASA](https://n.example/sar)")


def test_a_source_named_only_by_its_publisher_is_listed_with_its_title_from_the_page(monkeypatch):
    monkeypatch.setattr(library, "_pages", {"/library/radar-basics": {"sources": [
        {"n": 1, "title": "Synthetic Aperture Radar (SAR)", "publisher": "NASA Earthdata", "url": "https://n.example/sar"},
        {"n": 2, "title": "S1 Mission | SentiWiki", "publisher": "ESA", "url": "https://e.example/s1"},
    ]}})
    known = library.sources()
    assert known == {"https://n.example/sar": "[Synthetic Aperture Radar (SAR)](https://n.example/sar), NASA Earthdata",
                     "https://e.example/s1": "[S1 Mission | SentiWiki](https://e.example/s1), ESA"}
    text = ("Radar works through cloud ([NASA Earthdata](https://n.example/sar)). Sentinel-1 is C-band "
            "([ESA](https://e.example/s1)).\n\nSources:\n- [ESA](https://e.example/s1)")
    assert tidy_answer(text, None, known) == (
        "Radar works through cloud[1](https://n.example/sar). Sentinel-1 is C-band[2](https://e.example/s1).\n\n"
        "Sources:\n1. [Synthetic Aperture Radar (SAR)](https://n.example/sar), NASA Earthdata\n"
        "2. [S1 Mission | SentiWiki](https://e.example/s1), ESA")
