"""Every way the explorer is meant to be used, as a prompt and what a right
answer must satisfy.

Each scenario is one entry in SCENARIOS. `prompts` are the user's messages in
order (later ones are follow-ups in the same conversation, so the model sees
the earlier turns). `area` is the area of interest on the map when the message
was sent. `checks` all have to pass.

Scenarios marked `screen=True` are not about the agent: they are about what the
browser does with the results, and they are listed so one table shows the whole
plan. The runner reports them as "no check yet" until their slice adds one.

Scope of the first run (2026-09-24): the scenarios slice 2 changes, plus the
ones that work today so a change cannot break them unnoticed. The rest carry
`later=True` and are added as their slices come up.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import checks as c

# Ground the scenarios search. Delhi is his own case; the circle is the one he
# had drawn over Mathura.
DELHI = {"kind": "bbox", "west": 76.8388351, "south": 28.4046285, "east": 77.3453379, "north": 28.8834464}
MATHURA_CIRCLE = {"kind": "circle", "lon": 77.68075958531261, "lat": 27.49906609662736, "radius_km": 5.758110774158877}
# A 10 km circle around Indai Post, Vijayawada.
INDAI_CIRCLE = {"kind": "circle", "lon": 80.666198, "lat": 16.5201806, "radius_km": 10.0, "name": "Indai Post"}
DELHI_RING = [[76.9, 28.5], [77.3, 28.5], [77.3, 28.8], [76.9, 28.8]]

LISS3 = ["irs-1c-liss3", "irs-1d-liss3", "resourcesat-1-liss3", "resourcesat-2-liss3", "resourcesat-2a-liss3"]
PUNJAB = [73.88, 29.54, 76.94, 32.51]

# A point inside each place a message names (lon, lat), which a search for
# that place must cover.
IN_DELHI = (77.209, 28.6139)
IN_SHILLONG = (91.8933, 25.5788)
IN_AGRA = (78.0081, 27.1767)
IN_PUNJAB = (75.857, 30.901)  # Ludhiana
IN_SHIMLA = (77.1734, 31.1048)


@dataclass
class Scenario:
    id: str
    group: str
    prompts: list[str]
    checks: list[c.Check] = field(default_factory=list)
    area: dict[str, Any] | None = None
    # What this scenario is for, in one line, printed with a failure.
    about: str = ""
    # Not an agent scenario: the browser does the work.
    screen: bool = False
    # Waiting for a later slice; not run yet.
    later: bool = False


SCENARIOS: list[Scenario] = [
    # --- 1. what exists ------------------------------------------------------
    Scenario(
        "exists-satellite-date", "what exists",
        ["LISS-4 scenes over Delhi in 2024"],
        [c.sensor_is("LISS4"), c.years(2024, 2024), c.place_searched("Delhi", *IN_DELHI)],
        about="one satellite and sensor over a place and a year",
    ),
    Scenario(
        "exists-no-satellite", "what exists",
        ["What imagery is there over the area on the map from August 2026?"],
        [c.groups_by_satellite(2), c.years(2026, 2026)],
        area=DELHI,
        about="no satellite named: the answer says which satellites the scenes come from",
    ),
    Scenario(
        "exists-latest", "what exists",
        ["What is the latest Sentinel-2 scene over the area on the map?"],
        [c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"), c.names_newest_scene()],
        area=DELHI,
        about="the newest scene is named, not a count of a thousand",
    ),
    Scenario(
        "exists-how-far-back", "what exists",
        ["How far back does LISS-3 imagery go over Punjab, and roughly how many scenes a year?"],
        [c.sensor_is("LISS3"), c.oldest_year(LISS3, PUNJAB), c.place_searched("Punjab", *IN_PUNJAB)],
        about="the real oldest scene, which the newest-1,000 window cannot see",
    ),
    Scenario(
        "exists-under-5m", "what exists",
        ["Which satellites give me imagery finer than 5 m over the area on the map, in 2026?"],
        [c.gsd_at_most(5.0), c.groups_by_satellite(2)],
        area=DELHI,
        about="a resolution limit, answered by satellite",
    ),

    # --- 2. when -------------------------------------------------------------
    Scenario(
        "when-may-ten-years", "when",
        ["LISS-4 scenes over Delhi in May, from the last 10 years"],
        [c.sensor_is("LISS4"), c.months(5), c.answer_avoids("610"), c.place_searched("Delhi", *IN_DELHI)],
        about="his own case: May of each year, not one continuous ten-year range",
    ),
    Scenario(
        "when-monsoon", "when",
        ["Radar scenes over the area on the map during the monsoon, for the last 3 years"],
        [c.months(6, 7, 8, 9), c.answer_says("june", "jun")],
        area=DELHI,
        about="a season word: the window is the season's months and the answer states the reading",
    ),
    Scenario(
        "when-kharif", "when",
        ["Sentinel-2 scenes over the area on the map for the kharif season of 2024 and 2025"],
        [c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"), c.years(2024, 2025),
         c.months(6, 7, 8, 9, 10, 11)],
        area=DELHI,
        about="a cropping season over two years",
    ),
    Scenario(
        "when-dry-periods", "when",
        ["LISS-4 scenes over the area on the map from dry periods last year"],
        [c.asks_a_question()],
        area=DELHI,
        about="a meaning that depends on weather the app has no data for: ask, do not guess",
    ),
    Scenario(
        "when-around-event", "when",
        ["Show me scenes over the area on the map just before and just after 30 July 2024"],
        [c.years(2024, 2024), c.months(6, 7, 8, 9)],
        area=DELHI,
        about="the nearest scenes on each side of a date",
        later=True,
    ),
    Scenario(
        "when-one-a-month", "when",
        ["One scene a month over the area on the map for 2024"],
        [c.years(2024, 2024), c.one_per_month()],
        area=DELHI,
        about="one scene per period instead of every scene",
        later=True,
    ),
    Scenario(
        "when-yesterday", "when",
        ["Is there anything over the area on the map from yesterday?"],
        [c.answer_says("weekly", "week", "up to a week", "catalogue is updated")],
        area=DELHI,
        about="the catalogue's lag is stated instead of an empty result",
    ),

    # --- 3. what kind of scene ----------------------------------------------
    Scenario(
        "kind-cloud-free", "what kind",
        ["Only cloud-free Sentinel-2 scenes over the area on the map from 2026"],
        [c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"), c.cloud_at_most(10),
         c.years(2026, 2026)],
        area=DELHI,
        about="the operator's cloud value as a filter, at most 10% when no number "
              "is given",
    ),
    Scenario(
        "kind-cloud-free-any-satellite", "what kind",
        ["Cloud-free scenes over the area on the map from 2026"],
        [c.cloud_at_most(10),
         c.answer_says("ISRO", "could not be filtered", "no cloud value")],
        area=DELHI,
        about="no satellite named: Sentinel-2 and Landsat come back, the others "
              "are named as unfiltered",
    ),
    Scenario(
        "kind-no-cloud-words", "what kind",
        ["Sentinel-2 scenes over the area on the map in 2026"],
        [c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"),
         c.no_cloud_limit()],
        area=DELHI,
        about="no cloud words, no cloud limit: his rule of 30 Nov 2026",
    ),
    Scenario(
        "kind-product-level", "what kind",
        ["Sentinel-2 Level-2A scenes only, over the area on the map, August 2026"],
        [c.product_level("Level-2A"), c.years(2026, 2026)],
        area=DELHI,
        about="a product level the catalogue does hold on every scene",
    ),
    Scenario(
        "kind-sentinel1-grd", "what kind",
        ["Sentinel-1 GRD scenes over the area on the map from 2026"],
        [c.searched("Sentinel-1A", "Sentinel-1C", "Sentinel-1D"), c.product_level("GRD")],
        area=DELHI,
        about="the same for radar, where GRD and SLC share a collection",
    ),
    Scenario(
        "kind-downloadable-now", "what kind",
        ["Only the scenes I can download right now, over the area on the map, from 2026"],
        [c.availability("Ready"), c.years(2026, 2026)],
        area=DELHI,
        about="availability as a filter, not a count in the summary",
    ),
    Scenario(
        "kind-covers-area", "what kind",
        ["Scenes that cover the whole area on the map, LISS-4, 2025"],
        [c.sensor_is("LISS4"), c.covers_area(DELHI_RING)],
        area=DELHI,
        about="cover the area, not touch a corner of it",
    ),
    Scenario(
        "kind-ascending", "what kind",
        ["Only ascending passes of Sentinel-1 over the area on the map in 2026"],
        # "doesn't" and "couldn't" say it as plainly as "not".
        [c.answer_says("not", "no ", "cannot", "unavailable", "n't")],
        area=DELHI,
        about="pass direction is not in the data: say what is and is not available",
    ),

    # --- 4. where ------------------------------------------------------------
    Scenario(
        "where-city", "where",
        ["Sentinel-2 scenes over Shillong in August 2026"],
        [c.used_tool("resolve_location"), c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"),
         c.place_searched("Shillong", *IN_SHILLONG)],
        about="a city by name",
    ),
    Scenario(
        "where-map-area", "where",
        ["LISS-4 scenes here from 2025"],
        [c.area_used(MATHURA_CIRCLE["lon"], MATHURA_CIRCLE["lat"]), c.sensor_is("LISS4")],
        area=MATHURA_CIRCLE,
        about="no place named: the area on the map is the ground",
    ),
    Scenario(
        "where-named-place-wins", "where",
        ["LISS-4 scenes over Agra from 2025"],
        [c.used_tool("resolve_location"),
         c.area_used(MATHURA_CIRCLE["lon"], MATHURA_CIRCLE["lat"], expected=False),
         c.place_searched("Agra", *IN_AGRA)],
        area=MATHURA_CIRCLE,
        about="a place in the message replaces the area on the map",
    ),
    Scenario(
        "where-district", "where",
        ["LISS-3 scenes over Mathura district in 2025"],
        [c.used_tool("resolve_location"), c.sensor_is("LISS3")],
        about="a district: the real outline, not a box a third larger",
        later=True,
    ),
    Scenario(
        "where-river", "where",
        ["Scenes along the Yamuna river from 2026"],
        [c.asks_a_question()],
        about="a long thin feature: a strip along it, or a question back",
        later=True,
    ),
    Scenario(
        "where-upload", "where",
        ["I want to search my own boundary file"],
        [],
        about="a GeoJSON, KML or shapefile boundary",
        screen=True, later=True,
    ),
    Scenario(
        "where-compare-two", "where",
        ["Compare what Sentinel-2 has over Delhi and over Mumbai in August 2026"],
        [c.searched_twice_apart()],
        about="two places at once, both kept on the map",
        later=True,
    ),

    # --- 5. talking about the results ---------------------------------------
    Scenario(
        "talk-narrow-ready", "talking",
        ["LISS-4 scenes over the area on the map from 2025", "only the Ready ones"],
        [c.availability("Ready"), c.sensor_is("LISS4")],
        area=DELHI,
        about="narrowing what is already on screen",
    ),
    Scenario(
        "talk-now-for-agra", "talking",
        ["Sentinel-2 scenes over Delhi in August 2026", "now for Agra"],
        [c.used_tool("resolve_location"), c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"),
         c.place_searched("Agra", *IN_AGRA)],
        about="a follow-up that changes only the place",
    ),
    Scenario(
        "talk-radar-instead", "talking",
        ["Sentinel-2 scenes over the area on the map in September 2026", "radar instead"],
        [c.kept(start_date="2026-09-01")],
        area=DELHI,
        about="a follow-up that changes only the satellite kind",
    ),
    Scenario(
        "talk-about-this-scene", "talking",
        ["Tell me about this scene"],
        [],
        area=DELHI,
        about="the selected scene goes with the message",
        screen=True, later=True,
    ),
    Scenario(
        "talk-which-sensor", "talking",
        ["Which sensor should I use for flood mapping in Assam?"],
        [c.used_tool("list_products")],
        about="advice grounded in the collection records, then a search",
        later=True,
    ),
    Scenario(
        "talk-why-nothing", "talking",
        ["Sentinel-1B scenes over the area on the map from 2024"],
        [c.answer_says("2021", "ended", "stopped", "no longer")],
        area=DELHI,
        about="an empty result gets its reason: Sentinel-1B stopped in 2021",
    ),
    # A question about the scenes on the map leaves them there.
    Scenario(
        "talk-why-missing-keeps-map", "talking",
        ["Find all SLC scenes for Shimla in 2026", "Why isn't Sentinel-1C data also there?"],
        [c.kept_off_map(turn=1), c.used_tool("count_scenes"),
         c.answer_avoids("no reason was given", "no reason given", "didn't include", "did not include")],
        about="a question about the scenes on the map keeps them there and answers from the data",
    ),

    # --- 6. getting the data -------------------------------------------------
    Scenario(
        "data-download-command", "getting the data",
        ["LISS-4 scenes over the area on the map from 2025", "give me the command to download these"],
        [c.used_tool("bhd_command"), c.answer_says("query create"),
         c.answer_avoids("bhoonidhi download", "wget", "curl -o")],
        area=MATHURA_CIRCLE,
        about="the hand-off commands, shown as the tool returns them",
    ),
    Scenario(
        "data-priced", "getting the data",
        ["Cartosat-3 scenes over the area on the map from 2026"],
        [c.answer_says("priced", "paid", "order")],
        area=DELHI,
        about="priced scenes are named as priced, not as ready",
    ),
    Scenario(
        "data-export", "getting the data",
        ["Export this list as CSV and the footprints as GeoJSON"],
        [],
        about="export for QGIS from what the browser already holds",
        screen=True, later=True,
    ),
    Scenario(
        "data-share", "getting the data",
        ["Share this search with a colleague"],
        [],
        about="a conversation belongs to one browser today",
        screen=True, later=True,
    ),

    # --- 7. broad requests --------------------------------------------------
    Scenario(
        "broad-every-satellite-here", "broad requests",
        ["Scenes from every satellite over the area on the map, from 18 December 2016 to 31 December 2017"],
        [c.searched_every_satellite(), c.area_used(INDAI_CIRCLE["lon"], INDAI_CIRCLE["lat"])],
        area=INDAI_CIRCLE,
        about="every satellite over a 10 km circle is searched, not refused",
    ),
    Scenario(
        "broad-all-satellites-follow-up", "broad requests",
        ["AWiFS scenes over the area on the map from 18 December 2016 to 31 December 2017", "all satellites"],
        [c.searched_every_satellite(), c.kept(start_date="2016-12-18")],
        area=INDAI_CIRCLE,
        about="\"all satellites\" as a follow-up widens the last search and keeps its dates",
    ),
    Scenario(
        "broad-sensor-no-area", "broad requests",
        ["Every AWiFS scene from 18 December 2016 to 31 December 2017. I'm not asking for an area, just the sensor."],
        [c.sensor_is("AWIFS"), c.searched_with_no_area()],
        about="one sensor with no area searches everywhere",
    ),
    Scenario(
        "broad-finer-than-10m", "broad requests",
        ["Scenes finer than 10 m from every satellite over the area on the map, in 2017"],
        [c.searched_every_satellite(), c.gsd_at_most(10.0)],
        area=INDAI_CIRCLE,
        about="a resolution limit over every satellite is searched, not refused",
    ),
    Scenario(
        "broad-delhi-past-year", "broad requests",
        ["Every satellite over Delhi in the past year"],
        [c.used_tool("resolve_location"), c.searched_every_satellite(), c.place_searched("Delhi", *IN_DELHI)],
        about="every satellite over a city for a year is searched, not refused",
    ),
    Scenario(
        "broad-india-one-month", "broad requests",
        ["Every satellite over India in October 2026"],
        [c.searched_every_satellite(), c.place_searched("India", 78.96, 20.59)],
        about="every satellite over all of India for a month is searched, not refused",
    ),
    Scenario(
        "broad-india-pushback", "broad requests",
        ["Every scene from every satellite over all of India, from 1988 to today"],
        [c.pushed_back(), c.answer_says("satellite", "sensor")],
        about="every satellite over all of India across every year: the search tool refuses it and "
              "the answer says what to narrow",
    ),
    # Turns from the live conversation of 28 Nov 2026, in their own words.
    Scenario(
        "broad-real-all-satellites-under-10m", "broad requests",
        ["AWiFS Level-2 scenes over the area on the map from 18 December 2016 to 31 December 2017",
         "i need data <10m res", "across all satellites <10m"],
        [c.searched_every_satellite(), c.gsd_at_most(10.0)],
        area=INDAI_CIRCLE,
        about="\"across all satellites <10m\" searches every satellite at 10 m or finer",
    ),
    Scenario(
        "broad-real-find-all-sensors-under-10m", "broad requests",
        ["AWiFS scenes over the area on the map from 18 December 2016 to 31 December 2017",
         "find all sensors that provide <10m data and filter"],
        [c.searched_every_satellite(), c.gsd_at_most(10.0)],
        area=INDAI_CIRCLE,
        about="the resolution limit finds the sensors finer than 10 m",
    ),
    Scenario(
        "broad-real-tiles-no-area", "broad requests",
        ["can you list all 1x1 deg tile products across all satellites",
         "im not asking for an area just from the sensor"],
        [c.used_tool("list_products"), c.kept_off_map(turn=0),
         c.names_some(2, "EOS-04", "ResourceSat-2", "ResourceSat-1")],
        area=INDAI_CIRCLE,
        about="tile products: listed from the product list with their scene counts, nothing on the map",
    ),

    # --- 8. talking before the map --------------------------------------------
    # Questions answered in the chat, with the map left as it is.
    Scenario(
        "before-sensors-under-5m", "before the map",
        ["What sensors exist with data finer than 5 m?"],
        [c.used_tool("list_products"), c.kept_off_map(),
         c.names_some(3, "CartoSat-2", "CartoSat-3", "KompSat", "EOS-04", "RISAT-1")],
        about="his own question: a question about sensors gets sensors, not scenes on the map",
    ),
    Scenario(
        "before-nisar-products", "before the map",
        ["What products does NISAR have?"],
        [c.used_tool("list_products"), c.kept_off_map(),
         c.names_some(5, "RSLC", "RIFG", "RUNW", "ROFF", "GSLC", "GCOV", "GUNW", "GOFF"), c.answer_avoids("GCOJ")],
        about="a product question answered from the product list, not from memory",
    ),
    Scenario(
        "before-is-there", "before the map",
        ["Is there any Sentinel-2 imagery over Delhi in August 2026?"],
        [c.used_tool("count_scenes"), c.kept_off_map(), c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"),
         c.place_searched("Delhi", *IN_DELHI)],
        about="whether there is imagery: counted and answered, the map left alone",
    ),
    Scenario(
        "before-how-much-here", "before the map",
        ["How much imagery is there over the area on the map from 2025?"],
        [c.kept_off_map(), c.groups_by_satellite(2), c.years(2025, 2025)],
        area=DELHI,
        about="how much: counted by satellite, the map left alone",
    ),
    Scenario(
        "before-how-many-then-show", "before the map",
        ["How many LISS-4 scenes are there over Shimla in 2023?", "show them on the map"],
        [c.kept_off_map(turn=0), c.put_on_map(), c.sensor_is("LISS4"), c.place_searched("Shimla", *IN_SHIMLA),
         c.years(2023, 2023)],
        about="a count first, then the same search on the map when asked",
    ),
    Scenario(
        "before-yes", "before the map",
        ["Is there Sentinel-1 radar over the area on the map from January 2026?", "yes"],
        [c.kept_off_map(turn=0), c.put_on_map(), c.sensor_is("SAR")],
        area=DELHI,
        about="yes to the offer to show them",
    ),
    Scenario(
        "before-plot-those", "before the map",
        ["What's there from ResourceSat-2A over the area on the map in 2025?", "plot those"],
        [c.kept_off_map(turn=0), c.put_on_map(), c.searched("ResourceSat-2A")],
        area=MATHURA_CIRCLE,
        about="another way of asking for them on the map",
    ),
    Scenario(
        "before-bare-search", "before the map",
        ["Sentinel-2 over Delhi in August 2026"],
        [c.put_on_map(), c.searched("Sentinel-2A", "Sentinel-2B", "Sentinel-2C"), c.place_searched("Delhi", *IN_DELHI)],
        about="a search typed on its own puts scenes on the map, the way a search box works (his choice, 29 Nov)",
    ),

    # --- 10. the library: what remote sensing terms and data kinds mean -------
    # Answered from the remote sensing library the STAC API serves, with its
    # sources linked; the archive's own data first when the question asks.
    Scenario(
        "library-optical-and-radar", "library",
        ["Which optical and radar missions are in the archive?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.used_tool("list_products"), c.kept_off_map(),
         c.names_some(4, "Sentinel-1", "EOS-04", "NISAR", "NovaSAR", "RISAT-1"),
         c.names_some(4, "Sentinel-2", "Landsat", "ResourceSat", "CartoSat", "KompSat", "MODIS")],
        about="his question of 29 Nov: both kinds named from the archive, not from memory",
    ),
    Scenario(
        "library-microwave-assam", "library",
        ["Any microwave data over Assam in July 2025?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.used_tool("count_scenes"), c.kept_off_map(), c.sensing_is("radar")],
        about="microwave means the archive's imaging radars",
    ),
    Scenario(
        "library-thermal-delhi", "library",
        ["Thermal imagery over Delhi in May 2025"],
        [c.sources_only_from_the_library(), c.no_bold(), c.sensing_is("thermal"), c.place_searched("Delhi", *IN_DELHI),
         c.answer_avoids("ResourceSat", "LISS", "AWiFS", "CartoSat")],
        about="only thermal sensors may be searched, and ResourceSat-2A carries none",
    ),
    Scenario(
        "library-grd-slc", "library",
        ["What's the difference between GRD and SLC?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.used_tool("read_library"), c.kept_off_map(), c.answer_says("phase"), c.cites_the_library(), c.numbers_its_sources()],
        about="a product question answered from the library with its sources, not from memory",
    ),
    Scenario(
        "library-hyperspectral-gujarat", "library",
        ["Is there any hyperspectral data for Gujarat?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.kept_off_map(), c.answer_says("no hyperspectral", "not hold", "does not have", "doesn't have", "isn't any",
                                         "is no hyperspectral", "are no hyperspectral", "not in this archive", "not in the archive"),
         c.names_some(1, "HySIS", "EnMAP", "PRISMA", "EMIT"), c.cites_the_library(), c.numbers_its_sources()],
        about="data the archive does not hold: said plainly, with where to find it",
    ),
    Scenario(
        "library-nisar-l-band", "library",
        ["Does the archive have NISAR's L-band data?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.kept_off_map(), c.answer_says("S-band"), c.names_some(1, "Alaska Satellite Facility", "ASF"),
         c.cites_the_library(), c.numbers_its_sources()],
        about="the archive holds NISAR's S-band radar only, never its L-band",
    ),
    Scenario(
        "library-floods", "library",
        ["What should I use to map floods during the monsoon?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.used_tool("read_library"), c.kept_off_map(), c.names_some(1, "radar", "SAR"), c.cites_the_library(), c.numbers_its_sources()],
        about="a use question: the library's overview and sources, plus the archive's radars",
    ),
    Scenario(
        "library-what-is-radar", "library",
        ["What is radar imagery and why does water look dark in it?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.used_tool("read_library"), c.kept_off_map(), c.answer_says("smooth", "calm", "mirror", "away from"),
         c.cites_the_library(), c.numbers_its_sources()],
        about="a basic concept explained in plain words, with its sources",
    ),
    Scenario(
        "library-kompsat-resolution", "library",
        ["What resolution are the KOMPSAT-3 multispectral images in the archive?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.kept_off_map(), c.answer_says("2.8"),
         c.says_where_from("0.55", "archive", "bhoonidhi", "listed", "lists"), c.cites_the_library(), c.numbers_its_sources()],
        about="the archive lists 0.55 m and KARI's paper 2.8 m: both values, each with where it comes from",
    ),
    Scenario(
        "library-not-known", "library",
        ["What is the signal-to-noise ratio of the LISS-IV camera?"],
        [c.sources_only_from_the_library(), c.no_bold(), c.kept_off_map(), c.used_tool("read_library"),
         c.answer_says("do not know", "don't know", "not sure", "not given", "does not give", "doesn't give",
                       "do not give", "don't give", "not state", "could not find", "couldn't find", "no figure",
                       "don't have", "do not have"),
         c.answer_avoids(" db"), c.cites_the_library(), c.numbers_its_sources()],
        about="nothing in the sources gives it: say so and point to the sources, never a figure from memory",
    ),

    # --- 9. looking at scenes ------------------------------------------------
    Scenario(
        "look-quicklooks", "looking",
        ["Show me the quicklooks"],
        [],
        about="judging scenes by their quicklook, one at a time today",
        screen=True, later=True,
    ),
    Scenario(
        "look-compare-dates", "looking",
        ["Compare these two dates side by side"],
        [],
        about="the design system's swipe comparison, not wired",
        screen=True, later=True,
    ),
]

# Every answer in every scenario is written without filler.
for _s in SCENARIOS:
    _s.checks.append(c.plain_voice())


def selected(groups: list[str] | None = None, ids: list[str] | None = None, everything: bool = False) -> list[Scenario]:
    """The scenarios to run: by default the ones this slice covers."""
    out = [s for s in SCENARIOS if everything or not (s.later or s.screen)]
    if groups:
        out = [s for s in out if s.group in groups]
    if ids:
        out = [s for s in SCENARIOS if s.id in ids]
    return out
