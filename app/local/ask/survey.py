"""What Ask can look at, now. Looked up for each question and never remembered.

The state, the name and the reason of a connected tool are those of GET /v1/tools (app/local/tools/listing.py), which
asks the same checks that a call goes through. A tool that Ask has no file for in tools/ is told as that.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.local.ask import files, project, reasons
from app.local.ask.reasons import Notice
from app.local.ask.tools import TOOLS
from app.local.tools import listing

# VoxScribe's own data: always there. The names are what the page shows.
OWN = {"recordings": "Recordings", "documents": "Documents", "ideas": "Ideas and projects", "conversations": "Conversations"}

# Tools of the assistant that have nothing to look something up in.
_NOTHING_KEPT = frozenset({"calculator", "timers", "morning_brief"})

# How people name a source. Used where a model is not asked, or did not see that the person named one. A word alone is not
# enough: "her weather book" does not ask for the weather, nor "what we learned from things that failed" for an app.
_WORDS = {
    "book_library": r"\bmy (?:own )?(?:books?|library|bookshel(?:f|ves)|papers)\b|\bin the book library\b",
    "apple-calendar-and-reminders": r"\bmy (?:calendar|schedule|appointments|agenda)\b|\b(?:in|on) (?:the|my) calendar\b|\bapple reminders\b"
                                    r"|\bmeetings? (?:do|have) i\b|\bmy (?:next|upcoming) (?:meeting|appointment)s?\b",
    "things": r"\b[Ii]n Things\b|\b[Mm]y to-?dos?\b",
    "web_search": r"\bsearch the (?:web|internet)\b|\b(?:on|from) the (?:web|internet)[?.!]?$|\blook (?:it |this |that )?up online\b",
    "weather": r"\b(?:what(?:'s| is| will)|how(?:'s| is)) (?:be )?the weather\b|\bweather forecast\b|\bweather (?:today|tomorrow|this|next|on)\b|\bwill it (?:rain|snow)\b",
    "commitments": r"\bdid i promise\b|\bi promised\b|\bmy promises\b|\bwho owes me\b",
    "memory": r"\bdo you remember\b|\byou remember (?:about|of) me\b",
    "reminders": r"\bmy reminders\b",
    "recordings": r"\bmy (?:recordings?|scribes?|transcripts?)\b",
    "documents": r"\bmy (?:documents?|sources?|files?)\b",
    "ideas": r"\bmy (?:ideas?|projects?)\b",
}
_NAMED = {key: re.compile(words, 0 if key == "things" else re.I) for key, words in _WORDS.items()}
# Services that people keep such things in, and that VoxScribe has no connector for.
_ELSEWHERE = re.compile(r"\b(?:my|in|on|from|check|search)\s+(?:my\s+)?(gmail|outlook|e-?mails?|slack|whatsapp|notion|google drive|dropbox|evernote)\b", re.I)


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    state: str                      # ready, off, needs_setup, degraded, not_available
    code: str | None = None
    own: bool = False
    readable: bool = True           # Ask has a file for it

    @property
    def usable(self) -> bool:
        return self.state == listing.READY and self.readable

    def notice(self, code: str | None = None, part: str = "") -> Notice:
        why = code or (self.code if self.readable or self.state != listing.READY else "not_in_ask")
        return reasons.about(self.id, part or self.name, why, self.state)


@dataclass(frozen=True)
class Survey:
    sources: tuple[Source, ...]
    only: frozenset[str] = frozenset()      # what the person narrowed to; empty: everything that is connected
    project: bool = False                   # this is a session of a project
    files: bool = False                     # files were added to this question

    def of(self, tool: str) -> Source | None:
        """The source that a tool of Ask belongs to. None: one that is always there, or no tool of Ask."""
        return next((s for s in self.sources if tool in TOOLS and s.id == TOOLS[tool].source), None)

    def of_web(self) -> Source | None:
        return next((s for s in self.sources if s.id == "web_search"), None)

    def _asked_for(self, source: str) -> bool:
        return not self.only or source in self.only

    def usable(self) -> list[str]:
        """The names a plan may use now."""
        ready = {s.id for s in self.sources if s.usable and self._asked_for(s.id)}
        own = any(s.own and self._asked_for(s.id) for s in self.sources)
        here = self.project and self._asked_for(project.ONLY)
        # The web is never one of several places: what they keep and the web are not looked at for one question (web.py).
        return [name for name, t in TOOLS.items()
                if (t.source != "web_search" or self.only == {"web_search"}) and t.source in ready or (t.source == "own" and own) or (t.source == project.ONLY and here)
                or (t.source == files.SOURCE and self.files) or t.source == "earlier_questions"]

    def unusable(self) -> dict[str, Source]:
        """What exists and cannot be used, by the name a plan may give it."""
        return {f"use_{re.sub('[^a-z0-9]+', '_', s.id)}": s for s in self.sources if not s.usable and self._asked_for(s.id)}

    def told(self) -> tuple[str, str]:
        """The two lists of the plan step."""
        # A book's number is not known before it was found, so those that need one are not offered; ask_library finds it itself.
        can = "\n".join(f"{name}: {TOOLS[name].about}" for name in self.usable() if name not in ("read_pages", "get_outline", "search_library"))
        cannot = "\n".join(f"{name}: {s.name}" for name, s in self.unusable().items())
        return can, cannot or "none"

    def named(self, question: str) -> list[Source]:
        """The sources that the person's own words name."""
        return [s for s in self.sources if s.id in _NAMED and _NAMED[s.id].search(question)]


def elsewhere(question: str, said: Iterable[str] = ()) -> list[str]:
    """Services the question names that VoxScribe has no connector for. What a model said counts only when the question
    has that very name, with a capital, as a place to look in: "in Fastmail". A model says "population" here too, and it
    can neither put a name of its own on the page nor keep a question from being answered."""
    found = [m.group(1) for m in _ELSEWHERE.finditer(question)]
    for name in said:
        name = " ".join(name.split())
        if 2 <= len(name) <= 40 and name[0].isupper() and re.search(rf"\b(?:[Ii]n|[Oo]n|[Ff]rom|[Cc]heck|[Ss]earch|[Mm]y)\s+(?:my\s+)?{re.escape(name)}\b", question):
            found.append(name)
    return list({f.casefold(): f for f in found}.values())[:3]


def named_own(question: str) -> list[str]:
    """The sources of the person's own that the words name. The web and the weather are none."""
    return [key for key, words in _NAMED.items() if key not in ("web_search", "weather") and words.search(question)]


async def survey(app, only: Iterable[str] = (), *, in_project: bool = False, with_files: bool = False) -> Survey:
    rows = await listing.tools(app)
    adapters = {t.source for t in TOOLS.values()}
    own = [Source(key, name, listing.READY, own=True) for key, name in OWN.items()]
    connected = [Source(r["id"], r["name"], r["state"], r["reasonCode"], readable=r["id"] in adapters)
                 for r in rows if r["id"] not in _NOTHING_KEPT and r["reasonCode"] not in ("mode_not_allowed", "mode_restricted")]
    known = {s.id for s in (*own, *connected)} | ({project.ONLY} if in_project else set())
    return Survey((*own, *connected), frozenset(only) & known, in_project, with_files)
