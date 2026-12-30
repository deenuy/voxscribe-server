"""The first-party tools, as declarative records (TOOLS-CONNECTORS.md section 2.3).

  web.search       the thinker's search through searxNcrawl and SearXNG (delegate lane, remote network)
  reminder.create  "remind me to X at T": read back, set only on the next turn's yes (ask)
  reminder.list    "what reminders do I have?"
  reminder.cancel  "cancel my reminder to X": read back, cancelled only on a yes (ask)
  timer.start      "set a timer for ten minutes": started and announced at once (announce)
  timer.status     "how long is left on my timer?"
  timer.cancel     "cancel the timer": cancelled and announced at once (announce)
  calc.evaluate    arithmetic: in the engine for a voice turn, through a tool server for a run
  weather.forecast the weather for a named place (delegate lane, remote network)
  maps.*           places, ways and the weather from Google Maps (delegate lane, remote network; asked by code only)
  books.*          the person's library, read-only (delegate lane, on this network)
  apple.*          this Mac's calendars and Apple Reminders: read, and add one entry on a yes (ask)
  things.*         the to-do app Things on the person's own Mac: read, and add one to-do on a yes (ask)

The calculator (for a run), weather and books rows are served by tool servers (app/local/connectors/catalog.py says which). Their
summaries are written here: what a server says about its own tools never reaches a model.

Product modes (TOOLS-CONNECTORS.md section 6). Classroom has timers only (TC12): no reminder
about a child is stored, so the reminder tools are not offered there and a direct call is
refused with the timers-only line. Senior care has reminders and timers; a reminder whose words
the senior care gate refuses (the dosing rule) is never proposed (TC6, voice/reminder_dialog.py).
Both rules are flagged for review: children's data (TC12) and clinician review (TC6).

Arguments are what voice/spoken_time.py made of the person's words: an instant in UTC, the zone
it was said in, and the words the read-back speaks (`when`, `length`), which carry nothing the
instant does not. A reminder's own words (`text`) are kept on the audit row only as a digest and
a length. Scripted lines are filled only from validated arguments and the receipt; no line but
`success` may claim the action happened (the gate's action-claim rule replaces it unless this
turn has the receipt).
"""
from __future__ import annotations

from typing import NamedTuple

from app.local.tools.google_maps import MAPS_RECORDS, MAPS_SENDS
from app.local.tools.watching import SENDS, WATCH_RECORDS

WEB_SEARCH = "web.search"
REMINDER_CREATE = "reminder.create"
REMINDER_LIST = "reminder.list"
REMINDER_CANCEL = "reminder.cancel"
TIMER_START = "timer.start"
TIMER_STATUS = "timer.status"
TIMER_CANCEL = "timer.cancel"
CALC = "calc.evaluate"
WEATHER = "weather.forecast"
MEMORY_REMEMBER = "memory.remember"
MEMORY_FORGET = "memory.forget"
MEMORY_RECALL = "memory.recall"
MEMORY_CORRECT = "memory.correct"
COMMITMENT_NOTE = "commitment.note"
COMMITMENT_LIST = "commitment.list"
COMMITMENT_CLOSE = "commitment.close"
BRIEF_READ = "brief.read"
ADDED_CALL = "added.call"            # a tool of an MCP server the person added (connectors/added.py)
MAX_ADDED_TEXT = 20_000
APPLE_EVENTS = "apple.calendar_events"
APPLE_REMINDERS = "apple.reminders"
APPLE_CREATE_EVENT = "apple.create_calendar_event"
APPLE_CREATE_REMINDER = "apple.create_reminder"
THINGS_LIST = "things.list"
THINGS_FIND = "things.find"
THINGS_ADD = "things.add"
APPLE_TOOLS = (APPLE_EVENTS, APPLE_REMINDERS, APPLE_CREATE_EVENT, APPLE_CREATE_REMINDER)
BOOKS_FIND = "books.find"
BOOKS_DETAILS = "books.details"
BOOKS_PASSAGES = "books.passages"
BOOKS_PAGE = "books.page"
BOOKS_TOOLS = (BOOKS_FIND, BOOKS_DETAILS, BOOKS_PASSAGES, BOOKS_PAGE)


class Tool(NamedTuple):
    """One tool as a person knows it. Its actions are the records whose name starts with its key."""

    id: str
    name: str
    summary: str
    group: str
    sends: str | None = None    # what leaves the machine and to whom; None: nothing does


GROUPS = ("everyday", "knowledge", "calendar", "mail", "places", "web", "developer", "added")

# What GET /v1/tools lists, by the first part of a record's name. A record whose first part is not
# here stops the engine at start-up. Each tool has a page in docs/tools/, named after its id, and the
# index there repeats `sends` word for word (tests/test_tool_docs.py).
TOOLS: dict[str, Tool] = {
    "calc": Tool("calculator", "Calculator", "Works out sums exactly.", "everyday"),
    "weather": Tool("weather", "Weather", "The weather for a town or city.", "everyday",
                    sends="The place you ask about, to Open-Meteo"),
    "reminder": Tool("reminders", "Reminders", "Reminds you at the time you say.", "everyday"),
    "timer": Tool("timers", "Timers", "Counts down a length of time.", "everyday"),
    "memory": Tool("memory", "Memory", "Remembers what you ask it to, and forgets it.", "everyday"),
    "web": Tool("web_search", "Web search", "Looks up current facts on the web.", "web",
                sends="The words you ask to look up, to public search engines"),
    "watch": Tool("news_watch", "News watch", "Watches the news for one event and tells you.", "web", sends=SENDS),
    "maps": Tool("google_maps", "Google Maps", "Finds places, ways and the weather.", "places", sends=MAPS_SENDS),
    "books": Tool("book_library", "Book library", "Search your books by title, author or topic.", "knowledge"),
    "commitment": Tool("commitments", "Commitments", "Keeps what you promised and what you are waiting for.", "everyday"),
    "brief": Tool("morning_brief", "Morning brief", "Says what matters today, and reviews the week.", "everyday"),
    # One entry stands for all of them here; the list shows each that was added (listing.py).
    "added": Tool("added_connectors", "Added connectors", "Tools of MCP servers you added yourself.", "added",
                  sends="What you ask of it, to the server you added"),
    "apple": Tool("apple-calendar-and-reminders", "Apple Calendar and Reminders",
                  "Checks your plans, and adds events or reminders with your approval.", "calendar"),
    "things": Tool("things", "Things", "Reads your to-do lists in Things, and adds to-dos with your approval.", "everyday"),
}


def tool_key(record_name: str) -> str:
    return record_name.partition(".")[0]


ALL_MODES = ["personal", "ideascribe", "senior_care", "classroom"]
REMINDER_MODES = ["personal", "ideascribe", "senior_care"]       # classroom: timers only (TC12)

MAX_TIMER_S = 24 * 3600              # spoken_time.MAX_TIMER_DURATION
MAX_SUBJECT = 200                    # spoken_time.MAX_SUBJECT_CHARS

# A UTC instant as datetime.isoformat() writes it.
UTC_INSTANT = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00"
_DAY_OR_INSTANT = rf"\d{{4}}-\d{{2}}-\d{{2}}|{UTC_INSTANT}"
_INSTANT = {"type": "string", "maxLength": 40, "pattern": UTC_INSTANT, "description": "when it fires, UTC"}
_ROW_ID = {"type": "string", "maxLength": 64}
_ZONE = {"type": "string", "maxLength": 64, "pattern": r"[A-Za-z][A-Za-z0-9_+\-/]*",
         "description": "the IANA zone the time was said in"}
# Words a synthesizer says: letters, spaces, commas, hyphens and apostrophes. No digits.
_WORDS = r"[A-Za-z][A-Za-z ,'\-]*"
_WHEN = {"type": "string", "maxLength": 120, "pattern": _WORDS, "description": "the moment in words, as the read-back says it"}
_SUBJECT = {"type": "string", "maxLength": MAX_SUBJECT, "pattern": r"[^\r\n]+",
            "description": "what to be reminded of, in the person's words"}
_LENGTH = {"type": "string", "maxLength": 60, "pattern": _WORDS,
           "description": "the timer's length as said before 'timer'"}
_COUNT = {"type": "integer", "minimum": 0, "maximum": 10_000}
_NO_ARGS = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}

TIMERS_ONLY_LINE = REMINDER_REFUSED = "I can only set timers here."

MAX_RESULT_CHARS = 20_000            # what one read may put before a model
_QUERY = {"type": "string", "maxLength": 300, "pattern": r"[^\r\n]*\S[^\r\n]*",
          "description": "words to look for"}
_BOOK_ID = {"type": "integer", "minimum": 1, "maximum": 2**62,
            "description": "document_id from another books tool's result"}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 100_000}
_MORE = {"limit": {"type": "integer", "minimum": 1, "maximum": 10},
         "offset": {"type": "integer", "minimum": 0, "maximum": 40,
                    "description": "next_offset from the last result, for more"}}


MAX_REMEMBERED = 400
_REMEMBERED = {"type": "string", "maxLength": MAX_REMEMBERED, "pattern": r"[^\r\n]*\S[^\r\n]*", "description": "the thing itself, in the person's words"}
# What the person hears, each true of one outcome (app/local/memory_store/voice.py).
REMEMBERED = "Saved to memory."
REMEMBERED_WAITS = "Saved to memory, but I won't use it until you confirm it on the Memory screen."
REMEMBERED_CONFLICT = "Saved to memory, but it doesn't match something I already have. You can settle it on the Memory screen."
FORGOTTEN = "Removed from memory."
FORGOTTEN_OFFER = "Removed from memory. It's still in your chat history. Say \"delete it from my history too\" and I'll take it out there."
FORGOTTEN_EVERYWHERE = "Removed from memory, and from your chat history."
FORGOTTEN_IN_HISTORY = "Done. It's gone from your chat history too."


MAX_SAID = 300
_PERSONS_WORDS = {"type": "string", "maxLength": MAX_SAID, "pattern": r"[^\r\n]*\S[^\r\n]*",
                  "description": "the person's words"}


def _spoken(most: int) -> dict:
    """What an answer is made of: lines the engine filled from stored rows, and how many rows."""
    return _args({"said": {"type": "string", "maxLength": most}, "count": _COUNT}, "said")


def _args(properties: dict, *required: str) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _books(name: str, summary: str, args: dict, *, store: tuple = (), hashed: tuple = ()) -> dict:
    """One read of the library. The engine cannot see which words matter, so a query and a book's
    number are kept only as digests."""
    return {
        "name": name,
        "summary": summary,
        "args": args,
        "result": _args({"text": {"type": "string", "maxLength": MAX_RESULT_CHARS},
                         "result_count": _COUNT}, "text", "result_count"),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal"],
        "network": "local",
        "lane": "delegate",
        "timeout_ms": 15_000,
        "templates": {
            "success": "Here's what I found in your library.",
            "failure": "I can't reach your library right now.",
            "timeout": "I couldn't finish looking in your library.",
            "refused": "I can't look in your library here.",
            "invalid": "I can't look that up in your library as asked.",
        },
        "audit": {"store": list(store), "hash": list(hashed)},
        "untrusted_result": True,
        "private_result": True,
        "sends_composed_text": False,
    }


_TITLE = {"type": "string", "maxLength": MAX_SUBJECT, "pattern": r"[^\r\n]*\S[^\r\n]*",
          "description": "what to call it, in the person's words"}


def _apple(name: str, summary: str, args: dict, templates: tuple[str, ...], *, store: tuple = (),
           hashed: tuple = (), readback: str = "") -> dict:
    """This Mac's calendars and Apple Reminders (app/local/tools/apple.py): no network. A tool with
    a read-back is a write that asks first."""
    lines = dict(zip(("success", "failure", "timeout", "refused", "invalid"), templates, strict=True))
    return {
        "name": name,
        "summary": summary,
        "args": args,
        "result": (_args({"entry": _ROW_ID}, "entry") if readback else
                   _args({"text": {"type": "string", "maxLength": MAX_RESULT_CHARS},
                          "result_count": _COUNT, "more": {"type": "boolean"}},
                         "text", "result_count", "more")),
        "side_effect": "write" if readback else "read",
        "confirm": "ask" if readback else "none",
        "modes": ["personal", "ideascribe"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 5_000,
        "templates": {**lines, "readback": readback} if readback else lines,
        "audit": {"store": list(store), "hash": list(hashed)},
        "untrusted_result": not readback,
        "private_result": not readback,
        "sends_composed_text": False,
    }


def _things(name: str, summary: str, args: dict, templates: tuple[str, ...], *, readback: str = "", **audit: tuple) -> dict:
    """The to-do app Things (app/local/tools/things.py), like the calendars, but on the person's own Mac."""
    record = _apple(name, summary, args, templates, readback=readback, **audit)
    result = {"result": _args({"added": {"type": "boolean"}}, "added")} if readback else {}
    return {**record, **result, "modes": ["personal"], "timeout_ms": 8_000}


FIRST_PARTY: tuple[dict, ...] = (
    {
        "name": WEB_SEARCH,
        "summary": "Search the web for current facts, weather, news, prices or recent events.",
        "args": {
            "type": "object",
            "properties": {"query": {"type": "string", "maxLength": 500, "description": "a short question or keywords"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 20_000}, "result_count": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["text", "result_count"],
            "additionalProperties": False,
        },
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal", "ideascribe"],
        "network": "remote",
        "lane": "delegate",
        "timeout_ms": 7_000,
        "templates": {
            "success": "Here's what I found.",
            "failure": "I can't look that up right now.",
            "timeout": "I couldn't finish looking that up.",
            "refused": "I can't look things up online here.",
            "invalid": "I can't look that up as asked.",
        },
        "audit": {"store": [], "hash": ["query"]},
        "untrusted_result": True,
        "private_result": False,
        "sends_composed_text": True,
    },
    {
        "name": REMINDER_CREATE,
        "summary": "Set a reminder that is spoken and shown at the time asked for.",
        "args": {
            "type": "object",
            "properties": {"text": _SUBJECT, "fire_at": _INSTANT, "when": _WHEN,
                           "time_zone": _ZONE},
            "required": ["text", "fire_at", "when", "time_zone"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"reminder_id": _ROW_ID},
            "required": ["reminder_id"],
            "additionalProperties": False,
        },
        "side_effect": "write",
        "confirm": "ask",
        "modes": REMINDER_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            # spoken_time.READ_BACK_REMINDER, filled from the same validated value.
            "readback": "{when}, {text}. Shall I set it?",
            "success": "Reminder set.",
            "failure": "Sorry, I couldn't save that reminder.",
            "timeout": "I'm not sure that reminder was saved.",
            "refused": REMINDER_REFUSED,
            "invalid": "I couldn't set that reminder as asked.",
        },
        "audit": {"store": ["fire_at", "when", "time_zone"], "hash": ["text"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": REMINDER_LIST,
        "summary": "Read out the reminders still to come.",
        "args": _NO_ARGS,
        "result": {
            "type": "object",
            "properties": {"count": _COUNT},
            "required": ["count"],
            "additionalProperties": False,
        },
        "side_effect": "read",
        "confirm": "none",
        "modes": REMINDER_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "You have {count} reminders coming up.",
            "failure": "I couldn't read your reminders just now.",
            "timeout": "I couldn't read your reminders just now.",
            "refused": REMINDER_REFUSED,
            "invalid": "I couldn't read your reminders just now.",
        },
        "audit": {"store": [], "hash": []},
        "untrusted_result": False,
        "private_result": True,
        "sends_composed_text": False,
    },
    {
        "name": REMINDER_CANCEL,
        "summary": "Cancel one reminder that is still to come.",
        "args": {
            "type": "object",
            "properties": {"reminder_id": _ROW_ID, "when": _WHEN, "text": _SUBJECT},
            "required": ["reminder_id", "when", "text"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"reminder_id": _ROW_ID},
            "required": ["reminder_id"],
            "additionalProperties": False,
        },
        "side_effect": "write",
        "confirm": "ask",
        "modes": REMINDER_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "readback": "Cancel your reminder for {when}, {text}?",
            "success": "Okay, that reminder is cancelled.",
            "failure": "Sorry, I couldn't cancel that reminder.",
            "timeout": "I'm not sure that reminder was cancelled.",
            "refused": REMINDER_REFUSED,
            "invalid": "I couldn't tell which reminder to cancel.",
        },
        "audit": {"store": ["reminder_id", "when"], "hash": ["text"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": TIMER_START,
        "summary": "Start a timer for a length of time, announced at once.",
        "args": {
            "type": "object",
            "properties": {"duration_s": {"type": "integer", "minimum": 1,
                                          "maximum": MAX_TIMER_S},
                           "fire_at": _INSTANT, "length": _LENGTH, "time_zone": _ZONE},
            "required": ["duration_s", "fire_at", "length", "time_zone"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"timer_id": _ROW_ID},
            "required": ["timer_id"],
            "additionalProperties": False,
        },
        "side_effect": "write",
        "confirm": "announce",
        "modes": ALL_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            # spoken_time.ANNOUNCE_TIMER for a whole number of hours, minutes or seconds.
            "success": "{length} timer, starting now.",
            "failure": "Sorry, I couldn't start that timer.",
            "timeout": "I'm not sure that timer started.",
            "refused": "I can't run timers here.",
            "invalid": "I couldn't tell how long the timer should run.",
        },
        "audit": {"store": ["duration_s", "fire_at", "length", "time_zone"], "hash": []},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": TIMER_STATUS,
        "summary": "Say how long is left on the timers that are running.",
        "args": _NO_ARGS,
        "result": {
            "type": "object",
            "properties": {"count": _COUNT},
            "required": ["count"],
            "additionalProperties": False,
        },
        "side_effect": "read",
        "confirm": "none",
        "modes": ALL_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "You have {count} timers running.",
            "failure": "I couldn't check your timers just now.",
            "timeout": "I couldn't check your timers just now.",
            "refused": "I can't run timers here.",
            "invalid": "I couldn't check your timers just now.",
        },
        "audit": {"store": [], "hash": []},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": TIMER_CANCEL,
        "summary": "Cancel a running timer, announced at once.",
        "args": {
            "type": "object",
            "properties": {"timer_id": _ROW_ID, "length": _LENGTH},
            "required": ["timer_id", "length"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"timer_id": _ROW_ID},
            "required": ["timer_id"],
            "additionalProperties": False,
        },
        "side_effect": "write",
        "confirm": "announce",
        "modes": ALL_MODES,
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "{length} timer cancelled.",
            "failure": "Sorry, I couldn't cancel that timer.",
            "timeout": "I'm not sure that timer was cancelled.",
            "refused": "I can't run timers here.",
            "invalid": "I couldn't tell which timer to cancel.",
        },
        "audit": {"store": ["timer_id", "length"], "hash": []},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": MEMORY_REMEMBER,
        "summary": "Keep something the person asked to have remembered.",
        "args": _args({"what": _REMEMBERED}, "what"),
        "result": _args({"said": {"type": "string", "maxLength": 120, "enum": [REMEMBERED, REMEMBERED_WAITS, REMEMBERED_CONFLICT]}}, "said"),
        "side_effect": "write",
        "confirm": "announce",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "{said}",
            "failure": "Sorry, I couldn't keep that.",
            "timeout": "I'm not sure that was kept.",
            "refused": "I can't keep things in memory here.",
            "invalid": "I couldn't keep that as asked.",
        },
        "audit": {"store": [], "hash": ["what"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": MEMORY_FORGET,
        "summary": "Remove the one remembered thing that holds these words.",
        "args": _args({"what": _REMEMBERED, "history": {"type": "boolean", "description": "also remove it from the chat history"}}, "what"),
        "result": _args({"said": {"type": "string", "maxLength": 160, "enum": [FORGOTTEN, FORGOTTEN_OFFER, FORGOTTEN_EVERYWHERE, FORGOTTEN_IN_HISTORY]}}, "said"),
        "side_effect": "write",
        "confirm": "announce",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 6_000,
        "templates": {
            "success": "{said}",
            "failure": "I couldn't find one thing like that in memory. Say the whole sentence, or choose it on the Memory screen.",
            "timeout": "I'm not sure that was removed.",
            "refused": "I can't change memory here.",
            "invalid": "I couldn't tell what to forget.",
        },
        "audit": {"store": ["history"], "hash": ["what"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": MEMORY_RECALL,
        "summary": "Look up what the person asked to have remembered.",
        "args": _args({"about": {"type": "string", "maxLength": 200, "description": "what it is about"}}, "about"),
        "result": _args({"count": _COUNT}, "count"),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 1_000,
        "templates": {
            "success": "Here's what you told me.",
            "failure": "I can't look at my memory right now.",
            "timeout": "I can't look at my memory right now.",
            "refused": "I don't keep things in memory here.",
            "invalid": "I couldn't tell what to look for.",
        },
        "audit": {"store": [], "hash": ["about"]},
        "untrusted_result": False,
        "private_result": True,
        "sends_composed_text": False,
    },
    {
        "name": MEMORY_CORRECT,
        "summary": "Change one remembered thing that was just read out, as the person said.",
        "args": _args({"item_id": _ROW_ID, "what": _REMEMBERED}, "item_id", "what"),
        "result": _args({}),
        "side_effect": "write",
        "confirm": "announce",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "Changed in memory.",
            "failure": "I couldn't change that. You can do it on the Memory screen.",
            "timeout": "I'm not sure that was changed.",
            "refused": "I can't change memory here.",
            "invalid": "I couldn't change that as asked.",
        },
        "audit": {"store": ["item_id"], "hash": ["what"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": COMMITMENT_NOTE,
        "summary": "Write down something the person says they promised, or are waiting for.",
        "args": _args({"words": _PERSONS_WORDS}, "words"),
        "result": _spoken(400),
        "side_effect": "write",
        "confirm": "announce",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "{said}",
            "failure": "Sorry, I couldn't write that down.",
            "timeout": "I'm not sure that was written down.",
            "refused": "I can't keep track of promises here.",
            "invalid": "I couldn't write that down as you said it.",
        },
        "audit": {"store": [], "hash": ["words"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": COMMITMENT_LIST,
        "summary": "What the person promised, or what they are waiting for.",
        "args": _args({"direction": {"type": "string", "maxLength": 12, "enum": ["i_owe", "owed_to_me"]},
                       "person": {**_PERSONS_WORDS, "maxLength": 80, "description": "only with this person"}},
                      "direction"),
        "result": _spoken(1_200),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "{said}",
            "failure": "Sorry, I couldn't look that up.",
            "timeout": "That took too long, so I have no answer.",
            "refused": "I can't keep track of promises here.",
            "invalid": "I couldn't look that up as you asked it.",
        },
        "audit": {"store": ["direction"], "hash": ["person"]},
        "untrusted_result": False,
        "private_result": True,
        "sends_composed_text": False,
    },
    {
        "name": COMMITMENT_CLOSE,
        "summary": "Mark one commitment as done, because the person says so.",
        "args": _args({"which": {**_PERSONS_WORDS, "description": "words that name it; without them, the last one said"}}),
        "result": _spoken(400),
        "side_effect": "write",
        "confirm": "announce",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 2_000,
        "templates": {
            "success": "{said}",
            "failure": ("I'm not sure which one you mean, so nothing changed."
                        " Say mark, then a few of its words, then as done."),
            "timeout": "I'm not sure that was changed.",
            "refused": "I can't keep track of promises here.",
            "invalid": "I couldn't tell which one you mean.",
        },
        "audit": {"store": [], "hash": ["which"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": BRIEF_READ,
        "summary": "The short version of today's brief or of the weekly review.",
        "args": _args({"kind": {"type": "string", "maxLength": 4, "enum": ["day", "week"]}, "part": {"type": "string", "maxLength": 7, "enum": ["more", "first", "no_mail"]}}, "kind"),
        "result": _spoken(4_000),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 8_000,
        "templates": {
            "success": "{said}",
            "failure": "Sorry, I couldn't put your brief together.",
            "timeout": "Your brief is taking too long. Ask me again in a moment.",
            "refused": "I don't have a brief here.",
            "invalid": "I couldn't tell which brief you want.",
        },
        "audit": {"store": ["kind", "part"], "hash": []},
        "untrusted_result": True,
        "private_result": True,
        "sends_composed_text": False,
    },
    {
        "name": CALC,
        "summary": ("Work out arithmetic exactly: + - * / ^, sqrt(), parentheses, and percentages "
                    "as in '18% of 240' or '240 + 18%'."),
        "args": _args({"expression": {"type": "string", "maxLength": 200,
                                      "description": "the sum, in digits and symbols"}},
                      "expression"),
        "result": _args({"value": {"type": "string", "maxLength": 64,
                                   "pattern": r"-?\d+(\.\d+)?"},
                         "answer": {"type": "string", "maxLength": 64,
                                    "pattern": r"(about )?-?\d+(\.\d+)?( [a-z]+)?"}},
                        "value", "answer"),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal", "ideascribe"],
        "network": "none",
        "lane": "fast",
        "timeout_ms": 200,
        "templates": {
            "success": "That's {answer}.",
            "failure": "I can't work that one out.",
            "timeout": "I couldn't work that out in time.",
            "refused": "I can't do sums here.",
            "invalid": "I couldn't read that as a sum.",
        },
        "audit": {"store": [], "hash": ["expression"]},
        "untrusted_result": False,
        "private_result": False,
        "sends_composed_text": False,
    },
    {
        "name": WEATHER,
        "summary": "The weather for a named town or city: now, today, tomorrow or the coming week.",
        "args": _args({"place": {"type": "string", "maxLength": 100,
                                 "pattern": r"[^\W_][\w .,'\-]*",
                                 "description": "a town or city, with its region if needed"},
                       "period": {"type": "string", "maxLength": 8, "enum": ["today", "tomorrow", "week"]}},
                      "place", "period"),
        "result": _args({"summary": {"type": "string", "maxLength": 1_000}, "source": {"type": "string", "maxLength": 100},
                         "forecast": {"type": "string", "maxLength": 2_000},     # the numbers as JSON, for a screen
                         "result_count": _COUNT}, "summary", "source", "result_count"),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal", "ideascribe"],
        "network": "remote",
        "lane": "delegate",
        "timeout_ms": 12_000,
        "templates": {
            "success": "{summary}",
            "failure": "I can't get the weather right now.",
            "timeout": "I couldn't get the weather in time.",
            "refused": "I can't look up the weather here.",
            "invalid": "I need a town or city for the weather.",
        },
        "audit": {"store": ["period"], "hash": ["place"]},
        "untrusted_result": True,
        "private_result": False,
        "sends_composed_text": True,
    },
    *MAPS_RECORDS,
    {
        "name": ADDED_CALL,
        "summary": "Use one tool of an MCP server that the person added.",
        "args": _args({"connector": _ROW_ID, "tool": {"type": "string", "maxLength": 128},
                       "arguments": {"type": "string", "maxLength": 20_000}}, "connector", "tool", "arguments"),
        "result": _args({"text": {"type": "string", "maxLength": MAX_ADDED_TEXT}, "result_count": _COUNT}, "text", "result_count"),
        "side_effect": "read",
        "confirm": "none",
        "modes": ["personal"],
        "network": "remote",
        "lane": "delegate",
        "timeout_ms": 30_000,
        "templates": {
            "success": "Here's what it said.",
            "failure": "That connector didn't work just now.",
            "timeout": "That connector took too long.",
            "refused": "I can't use that connector here.",
            "invalid": "I couldn't ask that connector.",
        },
        "audit": {"store": ["connector", "tool"], "hash": ["arguments"]},
        "untrusted_result": True,
        "private_result": True,
        "sends_composed_text": True,
    },
    _books(BOOKS_FIND, "Find books, papers and articles in the person's library by title, author or subject.",
           _args({"query": _QUERY, **_MORE}, "query"), store=("limit", "offset"), hashed=("query",)),
    _books(BOOKS_DETAILS, "One book's authors, year, subjects, summary, and chapters with their pages.",
           _args({"document_id": _BOOK_ID}, "document_id"), hashed=("document_id",)),
    _books(BOOKS_PASSAGES, ("Find passages in the person's books by words and by meaning, each with its "
                            "title and page to cite."),
           _args({"query": _QUERY, **_MORE}, "query"), store=("limit", "offset"), hashed=("query",)),
    _books(BOOKS_PAGE, "The text of up to three pages of one book, in order.",
           _args({"document_id": _BOOK_ID, "start_page": _PAGE, "end_page": _PAGE},
                 "document_id", "start_page", "end_page"),
           store=("start_page", "end_page"), hashed=("document_id",)),
    _apple(APPLE_EVENTS, "The events on the person's calendar between two moments.",
           _args({"start": {**_INSTANT, "description": "from, UTC"},
                  "end": {**_INSTANT, "description": "to, UTC, at most a month later"}}, "start", "end"),
           ("Here's your calendar.", "I couldn't read your calendar just now.",
            "I couldn't reach your calendar in time.", "I can't read a calendar here.",
            "I can look at a day, this week or next week."), store=("start", "end")),
    _apple(APPLE_REMINDERS, "The open entries in Apple Reminders.", _NO_ARGS,
           ("Here are your Apple Reminders.", "I couldn't read your Apple Reminders just now.",
            "I couldn't reach your Apple Reminders in time.", "I can't read Apple Reminders here.",
            "I couldn't read your Apple Reminders just now.")),
    _apple(APPLE_CREATE_EVENT, "Add one event to the person's calendar.",
           _args({"title": _TITLE,
                  "start": {"type": "string", "maxLength": 40, "pattern": _DAY_OR_INSTANT,
                            "description": "a UTC moment, or a day for an all-day event"},
                  "end": {"type": "string", "maxLength": 40, "pattern": _DAY_OR_INSTANT,
                          "description": "the same kind; for days, the day after the last one"},
                  "when": _WHEN, "time_zone": _ZONE}, "title", "start", "end", "when", "time_zone"),
           ("It's added to your calendar.", "Sorry, I couldn't add that event.",
            "I'm not sure that event was saved.", "I can't add to a calendar here.",
            "I couldn't add that event as asked."),
           store=("start", "end", "when", "time_zone"), hashed=("title",),
           readback="{when}, {title}. Shall I add it to your calendar?"),
    _apple(APPLE_CREATE_REMINDER, "Add one entry to Apple Reminders, with or without a time.",
           _args({"title": _TITLE, "due": {**_INSTANT, "description": "when it is due, UTC"},
                  "when": _WHEN, "time_zone": _ZONE}, "title", "when", "time_zone"),
           ("It's added to your Apple Reminders.", "Sorry, I couldn't add that to Apple Reminders.",
            "I'm not sure that was saved in Apple Reminders.", "I can't use Apple Reminders here.",
            "I couldn't add that as asked."),
           store=("due", "when", "time_zone"), hashed=("title",),
           readback="{when}, {title}. Shall I add it to your Apple Reminders?"),
    _things(THINGS_LIST, "The open to-dos of one list or project in Things.",
            _args({"list": {"type": "string", "maxLength": 9, "enum": "today tomorrow upcoming anytime someday inbox deadlines repeating".split()}, "project": _TITLE}),
            ("Here are your to-dos.", "I couldn't read Things just now.", "Things took too long to answer.", "I can't use Things here.",
             "I couldn't tell which list in Things you mean."), store=("list",), hashed=("project",)),
    _things(THINGS_FIND, "Open to-dos in Things whose title has these words.", _args({"query": _QUERY}, "query"),
            ("Here's what I found in Things.", "I couldn't search Things just now.", "Things took too long to answer.",
             "I can't use Things here.", "I couldn't search Things for that."), hashed=("query",)),
    _things(THINGS_ADD, "Add one to-do to Things, with or without a day.",
            _args({"title": _TITLE, "on": {"type": "string", "maxLength": 16, "pattern": r"\d{4}-\d{2}-\d{2}(@\d{2}:\d{2})?"},
                   "when": _WHEN, "time_zone": _ZONE}, "title", "when", "time_zone"),
            ("It's added to Things.", "Sorry, I couldn't add that to Things.", "I'm not sure that was saved in Things.",
             "I can't use Things here.", "I couldn't add that as asked."), store=("on", "when", "time_zone"), hashed=("title",),
            readback="{when}, {title}. Shall I add it to Things?"),
    *WATCH_RECORDS,
)
