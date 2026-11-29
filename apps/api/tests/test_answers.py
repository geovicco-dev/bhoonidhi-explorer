"""The agent's answers after the tools have given the facts: offers of more
work at the end are taken out (agent.without_offers). The answers are real
ones from the live model on 29 Nov 2026."""
from __future__ import annotations

from bhoonidhi_api.agent import without_offers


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
