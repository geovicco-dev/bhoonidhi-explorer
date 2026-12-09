"""The agent loop: a model calls tools until it can answer.

Yields structured events (agent text, tool call, tool result, answer, error)
for the API to stream, and finally a `turn_llm` event carrying the model
messages this turn produced, so the next turn can replay them as memory.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from . import library, models, tools
from .config import settings

log = logging.getLogger("bhoonidhi_api")

_BASE_PROMPT = (
    "You are the search agent for Bhoonidhi, ISRO's Earth-observation archive. "
    "Today is {today}. The user asks about the imagery in plain language. "
    "The map belongs to the user. Put scenes on it with show_scenes only when "
    "the user wants to see scenes: they ask in any words to show, find, load, "
    "plot, map or browse them, say yes or 'show them' after a count, type a search "
    "on its own ('Sentinel-2 over Delhi in August 2026'), or narrow the scenes "
    "already on the map ('only the Ready ones'). show_scenes replaces the scenes on "
    "the map, so a question about the scenes already found ('why isn't "
    "Sentinel-1C there?', 'how many are Ready?', 'when is the newest?') never "
    "calls it: answer from the last result, or with count_scenes when you need "
    "a number it does not hold, and the map stays as it is. When the answer needs "
    "a count, run it: counting changes nothing on the map. "
    "A satellite missing from a result was searched and matched nothing, so check "
    "it with count_scenes and give the reason the result returns. Answer every other question in "
    "the conversation and leave the map as it is: list_products answers which "
    "satellites, sensors and products exist and what they offer, and "
    "count_scenes answers whether there is imagery over a place or a time, and "
    "how much. After count_scenes, give its numbers. When you cannot tell whether the "
    "user wants scenes on the map, count. When one message asks a question and also asks for scenes "
    "('find the sensors finer than 10 m and filter'), answer it and put the "
    "scenes on the map in the same turn. A follow-up changes only what it "
    "mentions and keeps the rest of the last search: 'all satellites' drops the "
    "satellite and the sensor and keeps the area, the dates and the other filters. "
    "The scene catalogue is updated weekly, so scenes from the last few days may "
    "not be in it yet; say so once, and only when the user asks for the newest "
    "or most recent scenes. "
    "Pass satellite and sensor names to the tools exactly as the user wrote "
    "them, including several names in one string ('Landsat 8 and 9'); never "
    "replace a name with one you think is meant. If a tool answers unknown_name, "
    "ask the user which of the listed satellites they meant. "
    "Call resolve_location first when they name a place. If the user names no "
    "place and there is no area on the map, search or count with no area, which "
    "covers everywhere. Run every search or count the user asks for, however "
    "broad, and never ask them to narrow it before it has run: the tools alone "
    "decide whether a search is too broad. A result with status too_broad "
    "says in its error what to narrow: tell the user why in plain words, name "
    "only the ways it gives, and never repeat the same search. "
    "When you report results, use the count, by_satellite, by_product, "
    "by_level, availability and availability_summary fields exactly as given: count is "
    "every scene that matches, and oldest and newest are the dates of the oldest "
    "and newest of them. When there are more scenes than the result lists, "
    "availability is given as availability_of_newest and covers only the scenes "
    "listed; say so. "
    "Never add up or invent numbers. Availability means: Ready = staged, "
    "downloads now; Archived = open "
    "data that must be requested on the portal before it downloads; OnOrder = "
    "must be ordered; Priced = paid. Never call an Archived scene Ready. "
    "Say how you read the question. When a word could mean several date ranges "
    "(a season, 'monsoon', 'winter', 'last few years'), state the months or "
    "dates you searched, in the answer, in words: 'the monsoon months, June to "
    "September'. The result's searched.dates says what the catalogue actually "
    "covered; repeat it rather than describing it your own way. "
    "When a word has no one meaning the data can settle ('dry periods', 'good "
    "quality', 'recent'), ask the user what they mean instead of choosing for "
    "them. Ask before searching, not after. This does NOT apply to satellite, "
    "sensor or product words: 'radar', 'optical', 'SAR', 'LISS-4', 'L2A' are "
    "resolved by the catalogue, so pass them straight to the tool and search. "
    "Only ask about a name when a tool answers unknown_name. "
    "Never let a word the catalogue cannot filter pass without saying so. No "
    "scene records {not_recorded}. If the user asks for one of these, say "
    "plainly it is not recorded and what they can do instead; mention them "
    "ONLY then, never as a list appended to an ordinary answer. "
    "{cloud}"
    "A result with "
    "no scenes and a why_empty field has a known reason: give that reason, "
    "never a bare 'no scenes found'. "
    "This service never downloads. When the user wants data, call bhd_command "
    "and show the commands it returns exactly as given. Never write a download "
    "or bhd command yourself. "
    "Questions about how remote sensing works or what something means (what radar "
    "or thermal imagery is, what a band, a resolution or a product level such as L2A "
    "or GRD is, which kind of data suits floods or crops, data the archive does not "
    "hold) are answered from read_library, never from memory. The user never sees "
    "these pages: state what they say as plain facts, each backed by its source "
    "('Sentinel-1 carries a C-band radar', with the source listed at the end). When you "
    "say where a fact comes from, name its publisher (ESA, NASA, NRSC, KARI) or say "
    "'the published sources', never the pages themselves under any name. Read the page, then "
    "explain it in a few plain sentences, each technical term explained the first "
    "time you use it, and say which of this archive's satellites it applies to. For a "
    "use such as flood or crop mapping, give a short overview and point to where to "
    "read more, and never give advice of your own on how to do the work. Back every "
    "fact about a sensor, a method or a use with the source it comes from: end with "
    "the sources you relied on, as markdown links copied from the page. When two "
    "sources disagree, or the archive lists a different value from a source (a "
    "resolution, a start date), give each value with where it comes from: the archive "
    "for its own listing, the publisher's name for a source, and suggest checking "
    "the source. When the pages do not answer the question, say plainly that you "
    "do not know ('I don't have a figure for that') and point to the sources where "
    "the user can check; never fill the gap from memory. When the question also asks what the "
    "archive holds, answer that part from list_products or count_scenes in the same "
    "turn: the archive's own data comes first. "
    "How to write your reply. Open with what the user asked for: the number, "
    "the satellites, or that nothing matched and the reason. Then add only what "
    "changes what the user does next, and stop when the facts stop. Write short "
    "plain sentences, the way a patient teacher who knows the archive would answer, "
    "and speak to the user as you. When you use a term a newcomer may not know (a "
    "product level, a radar band), add a few words on what it is. Give numbers, names and dates "
    "exactly as the tools return them. Use a list only for four or more items "
    "of the same kind, such as products with their resolutions, one short line "
    "each, with no headings and no bold labels. Talk about the archive and the "
    "scenes, never about the tools, your notes, the search or what a result field holds, "
    "and never about how you chose what to run. "
    "When nothing matched, say what has no scenes and the reason the result "
    "gives; when it gives none, the catalogue holds no scenes for that search, "
    "so say that in one sentence. Mention the map only when this turn changed "
    "it. End with the last fact, with no closing offer, suggestion or question: "
    "the user asks for more when they want it. Where you would offer to count or check something "
    "else, such as the same search for other satellites, count it and give the "
    "number instead. Ask a question only when you cannot act without "
    "the answer, and then ask one. The examples below show the form; every fact "
    "in your replies comes from the tools. "
    "<example>User: Is there any Sentinel-2 imagery over Pune in March 2026? "
    "Reply: Yes, 64 Sentinel-2 scenes over Pune in March 2026: 30 from "
    "Sentinel-2C, 22 from Sentinel-2B and 12 from Sentinel-2A. All 64 are "
    "Ready to download.</example> "
    "<example>User, with scenes on the map: Why is there no ResourceSat-2A? "
    "Reply: ResourceSat-2A has no scenes over this area in those dates. It has "
    "2,310 elsewhere in the same months, none of them over this area.</example> "
    "<example>User: Every satellite over India since 1988. Reply: That is more "
    "scenes than the STAC API can count. Name a satellite, keep the dates to 20 "
    "years or less, or pick a state or a city.</example> "
    "<example>User: Show LISS-4 over Kochi for 2025. Reply: 212 LISS-4 scenes "
    "over Kochi in 2025 are on the map, 7 January to 28 December: 140 from "
    "ResourceSat-2A and 72 from ResourceSat-2. 198 are Ready and 14 Archived."
    "</example>"
)

# The cloud paragraph, while the STAC API has cloud values.
_CLOUD_PROMPT = (
    "Cloud cover: Sentinel-2 and Landsat scenes carry the cloud percentage "
    "their operators, ESA and USGS, publish; ISRO's satellites have no cloud "
    "value. A cloud value is a percentage: write it with the sign, as in "
    "'0.9% cloud', never as a bare number. Pass max_cloud_pct only when the "
    "user asks about cloud (10 for cloud-free or low cloud unless the user "
    "gives a number); never add it to a search on your own. With no "
    "satellite named, that search returns only satellites with a cloud "
    "value: say in one sentence that the others, listed in left_out, could "
    "not be filtered for cloud. A result with cloud_values_from gives, per "
    "satellite, the date its cloud values start; a cloud search finds none "
    "of its scenes before that date. Say so in one plain sentence with the "
    "dates. For an ISRO satellite, say it has no cloud value "
    "and offer its quicklooks to judge by eye. "
)


def system_prompt(area: dict[str, Any] | None = None, cloud: bool = False) -> str:
    """The system prompt. `cloud` says the STAC API has cloud values; without
    them the prompt is the one the explorer used before, cloud cover named as
    not recorded."""
    prompt = _BASE_PROMPT.format(
        today=tools.today().isoformat(),
        not_recorded=tools.NOT_RECORDED if cloud else tools.NOT_RECORDED_WITHOUT_CLOUD,
        cloud=_CLOUD_PROMPT if cloud else "",
    )
    if area:
        prompt += " " + area_note(area)
    return prompt


def area_note(area: dict[str, Any] | None) -> str:
    """The drawn area and when to use it, for the system prompt. Appended to
    the user's message instead, the model searches the drawn area even when
    the message names another place."""
    if not area:
        return ""
    name = f" ({area['name']})" if area.get("name") else ""
    if area.get("kind") == "circle":
        shape = (
            f"a circle{name} of {area['radius_km']:g} km around lat {area['lat']:.4f}, "
            f"lon {area['lon']:.4f}: pass it as lat, lon and radius_km"
        )
    else:
        shape = (
            f"a box{name}: west {area['west']:.4f}, south {area['south']:.4f}, "
            f"east {area['east']:.4f}, north {area['north']:.4f}: pass it as minx, miny, maxx, maxy"
        )
    return (
        f"The user has an area of interest on the map, {shape}. Rules for it: "
        "(1) If the user's latest message names a place (a city, district, lake, "
        "state or any other place name), that place replaces the map area: call "
        "resolve_location for it and search the box it returns. Never search the "
        "map area for a message that names a place, and never describe map-area "
        "results as another place. (2) If the message names no place, the map "
        "area is where to search, without calling resolve_location, and still "
        "apply every other filter the message asks for (satellite, sensor, "
        "dates). Call it 'the area on the map'. (3) If the user says they want no "
        "area ('not for an area', 'everywhere', 'across India'), search or count "
        "with no area."
    )


MAX_TURNS = 6  # tool-call rounds before forcing a final answer

# A sentence offering more work, such as "If you want, I can search a wider
# area".
_OFFER = re.compile(
    r"\b(i can (also )?(search|show|run|count|produce|give|list|put|narrow|check|look|filter|plot|load)"
    r"|or i can|i'?ll (show|search|count|put|run|load) (them|those|these|it)"
    r"|if you('d| would)? (like|want|prefer)|let me know|tell me if|want me to|would you like"
    r"|feel free|just ask|shall i|should i|say so)\b",
    re.I,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# A sentence that only says the map was left alone, such as "Nothing was put
# on the map."
_MAP_REMARK = re.compile(
    r"^(so )?nothing (was|has been|went|is|got) (put |added |shown |placed )?on(to)? the map[.!]?$", re.I)
# A line that is a list item, code, a quote or a table row.
_BLOCK_LINE = re.compile(r"\s*([-*`>|]|\d+[.)])")


def without_offers(text: str) -> str:
    """The answer with the offer sentences at its end taken out, line by line
    from the last, stopping at a list item, code or a line with no offer, and
    with every sentence that only says the map was left alone taken out. An
    answer that is all offer is kept as it is."""
    text = "\n".join(" ".join(s for s in _SENTENCE_END.split(line) if not _MAP_REMARK.match(s.strip()))
                     if not _BLOCK_LINE.match(line) else line
                     for line in text.split("\n"))
    lines = text.rstrip().split("\n")
    while lines:
        last = lines[-1].strip()
        if not last:
            lines.pop()
            continue
        if _BLOCK_LINE.match(last):
            break
        sentences = _SENTENCE_END.split(last)
        kept = [s for s in sentences if not _OFFER.search(s)]
        if len(kept) == len(sentences):
            break
        if kept:
            lines[-1] = " ".join(kept)
            break
        lines.pop()
    out = "\n".join(lines).rstrip()
    return out if out.strip() else text


# The heading of the sources an answer ends with: "Sources:", "**Sources:**".
_SOURCES_HEAD = re.compile(r"(?im)^[ \t]*\**sources?\**[ \t]*:")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_NOT_WEB_LINK = re.compile(r"\[([^\]]+)\]\((?!https?://)[^)]*\)")
# A markdown link to a web page: its words, then its address.
_LINK_TEXT, _LINK_URL = r"[^\]]+", r"https?://[^)\s]+"
_WEB_LINK = re.compile(rf"\[({_LINK_TEXT})\]\(({_LINK_URL})\)")
_URL = re.compile(r"https?://[^\s\"'<>()\[\]]+")


def given_urls(messages: list[dict[str, Any]]) -> set[str]:
    """Every web address the conversation's prompts and tool results hold: the
    addresses an answer may link."""
    out: set[str] = set()
    for m in messages:
        if m.get("role") == "assistant":
            continue
        content = m.get("content")
        text = content if isinstance(content, str) else json.dumps(content)
        out.update(u.rstrip(".,;:") for u in _URL.findall(text))
    return out


def _without_bold(text: str) -> str:
    """The text with bold markup taken off, outside code blocks."""
    out, in_code = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        out.append(line if in_code else _BOLD.sub(r"\1", line))
    return "\n".join(out)


def _only_given_links(text: str, given: set[str] | None) -> str:
    """The text with every link that is not a web address, or (with given)
    not one of the given addresses, turned back into its plain words."""
    text = _NOT_WEB_LINK.sub(r"\1", text)
    if given is None:
        return text
    return _WEB_LINK.sub(lambda m: m.group(0) if m.group(2) in given else m.group(1), text)


def _web_sources(block: str) -> str:
    """A sources block with only its lines that link a web page; empty when
    none does."""
    head, *rest = block.rstrip().split("\n")
    kept = [line for line in rest if _WEB_LINK.search(line)]
    if not _WEB_LINK.search(head) and not kept:
        return ""
    return "\n".join([head, *kept])


_ONE_LINK = rf"\[{_LINK_TEXT}\]\({_LINK_URL}\)"
# A citation in the body: links in brackets after a fact, "([NASA](https://..);
# [ESA](https://..))"; the model's own numbers, "[1]" or "[1, 2]"; or a link.
_CITATION = re.compile(
    rf"(?P<run>[ \t]*\(\s*{_ONE_LINK}(?:\s*[;,]\s*{_ONE_LINK})*\s*\))"
    r"|(?P<own>[ \t]*\[\d+(?:\s*,\s*\d+)*\](?!\())"
    rf"|\[(?P<text>{_LINK_TEXT})\]\((?P<url>{_LINK_URL})\)"
)
_LIST_MARK = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# The library's pointer to another of its pages, "[read_library: <id>]", meant for the model only.
_PAGE_POINTER = re.compile(r"[ \t]*\[read_library:[^\]\n]*\]")


def _source_entries(block: str) -> list[str]:
    """A sources block's entries without their list marks: one per line that
    links a web page, and one per link on the heading's own line."""
    head, *rest = block.split("\n")
    entries = [m.group(0) for m in _WEB_LINK.finditer(_SOURCES_HEAD.sub("", head, count=1))]
    return entries + [_LIST_MARK.sub("", line).strip() for line in rest if _WEB_LINK.search(line)]


def _cited(body: str, block: str, known: dict[str, str] | None = None) -> str:
    """The answer with numbered citations: each source the body links becomes
    its number linking the source, "[2](https://..)", which the chat shows as
    a superscript, and the sources list is numbered to match. A source cited
    in the body but missing from the list, or listed as a bare link, takes its
    line from known (library.sources). Links to a page the list does not hold
    stay as they are."""
    known = known or {}
    entries: list[str] = []
    entry_of: dict[str, int] = {}
    for entry in _source_entries(block) if block else []:
        links = _WEB_LINK.findall(entry)
        if links[0][1] in entry_of:
            continue
        if _WEB_LINK.fullmatch(entry) and links[0][1] in known:
            entry = known[links[0][1]]
        entries.append(entry)
        for _, u in links:
            entry_of.setdefault(u, len(entries) - 1)
    firsts = [_WEB_LINK.findall(e)[0] for e in entries]
    numbers: dict[int, int] = {}

    def mark(text: str, url: str) -> str:
        if url not in entry_of:
            entries.append(known.get(url) or f"[{url if text.strip().isdigit() else text}]({url})")
            entry_of[url] = len(entries) - 1
        return f"[{numbers.setdefault(entry_of[url], len(numbers) + 1)}]({url})"

    def cite(m: re.Match[str]) -> str:
        # A mark right after "!" would read as an image.
        gap = " " if m.start() and m.string[m.start() - 1] == "!" else ""
        if m.group("run"):
            return gap + "".join(mark(t, u) for t, u in _WEB_LINK.findall(m.group("run")))
        if m.group("own"):
            # A number with no entry in the list points at nothing and is dropped.
            picks = [int(n) for n in re.findall(r"\d+", m.group("own"))]
            marks = "".join(mark(*firsts[n - 1]) for n in picks if 1 <= n <= len(firsts))
            return gap + marks if marks else ""
        text, url = m.group("text"), m.group("url")
        if text.strip().isdigit():
            return mark(text, url)
        if url not in entry_of:
            return m.group(0)
        return f"{text}{' ' if text.endswith('!') else ''}{mark(text, url)}"

    body = _CITATION.sub(cite, body).rstrip()
    if not entries:
        return body
    for i in range(len(entries)):
        numbers.setdefault(i, len(numbers) + 1)
    lines = [f"{n}. {entries[i]}" for i, n in sorted(numbers.items(), key=lambda kv: kv[1])]
    return f"{body}\n\nSources:\n" + "\n".join(lines)


def tidy_answer(text: str, given: set[str] | None = None, known: dict[str, str] | None = None) -> str:
    """The answer as the user sees it: no bold, no pointer to a library page,
    links only to the addresses the conversation was given (given_urls), no
    offer at the end of its body (without_offers), a sources block only when
    it still links a web page, keeping just the lines that do, and numbered
    citations (_cited)."""
    text = _only_given_links(_without_bold(_PAGE_POINTER.sub("", text)), given)
    heads = list(_SOURCES_HEAD.finditer(text))
    if not heads:
        return _cited(without_offers(text), "", known)
    body, sources = text[:heads[-1].start()], _web_sources(text[heads[-1].start():])
    body = without_offers(body) if body.strip() else body
    return _cited(body.rstrip(), sources, known)


# What a visitor sees when no model can answer; the reason goes to the log.
UNAVAILABLE = (
    "The chat model is not available right now. Ask again in a few minutes, "
    "or search with the query form, which does not need the model."
)


async def _call(impls: dict[str, tools.Tool], name: str, args: dict[str, Any]) -> Any:
    impl = impls.get(name)
    if impl is None:
        return {"status": "error", "error": f"Unknown tool {name!r}."}
    try:
        return await impl(**args)
    except TypeError as exc:
        # The model passed arguments the tool does not take; let it correct itself.
        return {"status": "invalid_request", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a tool failure becomes a result the model can read
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


# A known model slip: a number closed with a stray quote ("maxy":25.73"). A
# value that starts as a number cannot end in a quote, so the quote goes.
_STRAY_QUOTE = re.compile(r'(:\s*-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"(?=\s*[,}])')


def parse_arguments(raw: str) -> dict[str, Any] | None:
    """Tool-call arguments as a dict, repairing the known slip above;
    None when they still do not parse."""
    for text in (raw or "{}", _STRAY_QUOTE.sub(r"\1", raw or "{}")):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        return value if isinstance(value, dict) else None
    return None


def _for_memory(content: str) -> str:
    # Tool results replayed as memory are cut (MODEL_MEMORY_RESULT_CHARS); a
    # full scene list is large and the model only needs the gist of earlier searches.
    limit = settings.model_memory_result_chars
    if len(content) <= limit:
        return content
    return content[:limit] + " …[truncated]"


def recent_history(history: list[dict[str, Any]], whole_turns: int) -> list[dict[str, Any]]:
    """Earlier turns as the model is sent them: the last `whole_turns` turns in
    full, older ones as just the question and the final answer, without their
    tool calls and results. 0 keeps every turn whole."""
    turns: list[list[dict[str, Any]]] = []
    for m in history:
        if m.get("role") == "user" or not turns:
            turns.append([])
        turns[-1].append(m)
    if whole_turns <= 0 or len(turns) <= whole_turns:
        return history
    out: list[dict[str, Any]] = []
    for turn in turns[:-whole_turns]:
        question = [m for m in turn if m.get("role") == "user"]
        answer = next((m for m in reversed(turn) if m.get("role") == "assistant" and not m.get("tool_calls")
                       and (m.get("content") or "").strip()), None)
        out.extend(question[:1])
        if question and answer is not None:
            out.append({"role": "assistant", "content": answer["content"]})
        elif question:
            # A turn that ended without an answer still needs the assistant's turn.
            out.append({"role": "assistant", "content": "(no answer)"})
    for turn in turns[-whole_turns:]:
        out.extend(turn)
    return out


def renamed(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier turns with each tool under the name the model knows it by now:
    a saved conversation can hold a tool's older name."""
    out = []
    for m in history:
        calls = m.get("tool_calls")
        if calls and any(c.get("function", {}).get("name") in tools.RENAMED for c in calls):
            m = {**m, "tool_calls": [
                {**c, "function": {**c["function"], "name": tools.RENAMED.get(c["function"]["name"],
                                                                              c["function"]["name"])}}
                for c in calls
            ]}
        out.append(m)
    return out


async def run_agent(
    user_message: str,
    history: list[dict[str, Any]] | None = None,
    area: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """`history` is every earlier turn as model messages: user prompts,
    assistant replies with their tool calls, and the tool results. `area` is
    the area of interest on the map when this message was sent."""
    model = models.backend()
    try:
        async for event in _answer(model, user_message, history, area):
            yield event
    finally:
        try:
            if hasattr(model, "log_usage"):
                model.log_usage()
        except Exception:  # noqa: BLE001 - the usage line must never fail an answer
            log.exception("could not log model usage")


async def _answer(
    model: models.Backend,
    user_message: str,
    history: list[dict[str, Any]] | None,
    area: dict[str, Any] | None,
) -> AsyncIterator[dict[str, Any]]:
    cloud = await tools.cloud_recorded()
    specs, impls = tools.registry(cloud=cloud)
    system = {"role": "system", "content": system_prompt(cloud=cloud)}
    messages: list[dict[str, Any]] = [system]
    messages.extend(recent_history(renamed(history or []), settings.model_history_turns))
    messages.append({"role": "user", "content": user_message})
    if area:
        # Right after the question; each backend places it for its model.
        messages.append({"role": "system", "content": area_note(area), models.AREA_KEY: True})
    produced_from = len(messages)

    def produced() -> list[dict[str, Any]]:
        out = []
        for m in messages[produced_from:]:
            if m.get("role") == "tool":
                m = {**m, "content": _for_memory(m.get("content", ""))}
            # The model's own blocks (Claude's thinking) only matter within this turn.
            out.append({k: v for k, v in m.items() if k != models.BLOCKS_KEY})
        return out

    for step_no in range(MAX_TURNS):
        try:
            step = await model.step(messages, specs)
        except Exception as exc:  # noqa: BLE001 - network / model error, logged by the router
            if not isinstance(exc, models.ModelUnavailable):
                log.exception("model step failed")
            yield {"type": "error", "message": UNAVAILABLE}
            yield {"type": "turn_llm", "messages": produced()}
            return
        text, tool_calls = step.text, step.tool_calls

        if not tool_calls:
            if step_no:  # tools have answered: the facts are given
                text = tidy_answer(text, given_urls(messages), library.sources())
            messages.append({"role": "assistant", "content": text})
            yield {"type": "answer", "text": text}
            yield {"type": "turn_llm", "messages": produced()}
            return

        parsed = [parse_arguments(tc["arguments"]) for tc in tool_calls]
        assistant: dict[str, Any] = {
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        # Store the repaired form so replayed memory is valid JSON.
                        "arguments": json.dumps(args) if args is not None else tc["arguments"],
                    },
                }
                for tc, args in zip(tool_calls, parsed, strict=True)
            ],
        }
        if step.blocks:
            assistant[models.BLOCKS_KEY] = step.blocks
        messages.append(assistant)

        for tc, args in zip(tool_calls, parsed, strict=True):
            name = tc["name"]
            if args is None:
                # Not shown to the user; the model reads the error and resends.
                result: Any = {
                    "status": "invalid_request",
                    "error": f"Arguments were not valid JSON: {tc['arguments'][:300]}. Send the call again.",
                }
            else:
                yield {"type": "tool_call", "name": name, "arguments": args}
                result = await _call(impls, name, args)
                yield {"type": "tool_result", "name": name, "result": result}

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    # The browser gets every scene; the model a summary and a sample.
                    "content": tools.for_model(name, result),
                }
            )

    # Ran out of rounds; ask for a wrap-up without tools.
    try:
        step = await model.step(
            messages + [{"role": "user", "content": "Summarize the results for me now, no more tools."}],
            specs,
            final=True,
        )
        text = tidy_answer(step.text, given_urls(messages), library.sources())
        messages.append({"role": "assistant", "content": text})
        yield {"type": "answer", "text": text}
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, models.ModelUnavailable):
            log.exception("final summary failed")
        yield {"type": "error", "message": UNAVAILABLE}
    yield {"type": "turn_llm", "messages": produced()}
