"""What matters to the person: priorities, people and noise (VOX-AGT-014).

These are facts in shared memory (app/local/memory_store/), stated by the person, and nowhere else.
So each one is on the Memory screen, where a correction or a deletion counts here too. The predicate
says which kind a fact is, and the subject which one:

    predicate   subject               content
    priority    1 to 5, its rank      "A priority of mine: finish the kitchen"
    person      the name              "Matters to me: Sam Rivera, my manager"
    noise       the entry             "Noise to me: football"

The first words are there for a role that recalls the fact without its predicate. Only items the
person stated or confirmed are read (MemoryStore.stated_facts), so nothing inferred or from outside
ranks a brief.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.local.memory_store import records as r
from app.local.memory_store import service
from app.local.memory_store.scan import scan
from app.local.memory_store.store import MemoryStore

MAX_PRIORITIES, MAX_PEOPLE, MAX_NOISE = 5, 25, 25
MAX_CHARS = 120

PRIORITY, PERSON, NOISE = "priority", "person", "noise"
_LEAD = {PRIORITY: "A priority of mine: ", PERSON: "Matters to me: ", NOISE: "Noise to me: "}


@dataclass(frozen=True)
class Person:
    name: str
    who: str = ""


@dataclass(frozen=True)
class WorkingContext:
    priorities: tuple[str, ...] = ()        # the first matters most
    people: tuple[Person, ...] = ()
    noise: tuple[str, ...] = ()


class ContextRefused(Exception):
    """An entry that is not kept. `kind` and `reason` name it; no word of it is in here."""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(f"{kind}: {reason}")
        self.kind, self.reason = kind, reason


# ── reading and writing ──────────────────────────────────────────────────────


def _words_of(item: r.Item) -> str:
    """The person's words without the lead; all of them when they rewrote the fact on the Memory screen."""
    return item.content.removeprefix(_LEAD[item.predicate]).strip()


def _person(text: str) -> Person:
    name, _, who = text.partition(",")
    return Person(name.strip(), who.strip())


async def read(app) -> WorkingContext:
    store = MemoryStore.for_app(app)
    priorities, people, noise = [await store.stated_facts(p) for p in (PRIORITY, PERSON, NOISE)]
    return WorkingContext(tuple(map(_words_of, priorities)), tuple(_person(_words_of(i)) for i in people),
                          tuple(map(_words_of, noise)))


def _clean(kind: str, entries, most: int) -> list[str]:
    seen, out = set(), []
    for entry in entries:
        text = " ".join(entry.split())
        if not text or text.casefold() in seen:
            continue
        if len(text) > MAX_CHARS:
            raise ContextRefused(kind, "too_long")
        if found := scan(_LEAD[kind] + text):
            raise ContextRefused(kind, found)
        seen.add(text.casefold())
        out.append(text)
    if len(out) > most:
        raise ContextRefused(kind, "too_many")
    return out


async def replace(app, wanted: WorkingContext) -> WorkingContext:
    """Make exactly these the person's context. Everything is checked before anything is written.
    What did not change is left alone, with its history. Raises ContextRefused."""
    priorities = _clean(PRIORITY, wanted.priorities, MAX_PRIORITIES)
    names: dict[str, str] = {}
    for p in wanted.people:
        name, who = " ".join(p.name.replace(",", " ").split()), " ".join(p.who.split())
        if name:
            names.setdefault(name.casefold(), f"{name}, {who}" if who else name)
    people = _clean(PERSON, names.values(), MAX_PEOPLE)
    noise = _clean(NOISE, wanted.noise, MAX_NOISE)
    for kind, facts in ((PRIORITY, {str(n): text for n, text in enumerate(priorities, 1)}),
                        (PERSON, {_person(text).name.casefold(): text for text in people}),
                        (NOISE, {text.casefold(): text for text in noise})):
        await _replace_kind(app, kind, facts)
    return await read(app)


async def _replace_kind(app, kind: str, facts: dict[str, str]) -> None:
    store = MemoryStore.for_app(app)
    for item in await store.stated_facts(kind):
        if item.subject not in facts:
            await store.delete(item.id)
        elif _words_of(item) == facts[item.subject]:
            del facts[item.subject]
    for subject, text in facts.items():
        await service.remember(app, r.NewItem(scope=r.PERSON, type=r.SEMANTIC, content=_LEAD[kind] + text,
                                              source_kind=r.OWNER, subject=subject, predicate=kind))


# ── does a line touch it ─────────────────────────────────────────────────────

# Words that say nothing about which priority it is.
_PLAIN = frozenset("""
a an and are at be been better by do done for from get getting give go going good have in into is it keep
launch make making more my new of off on one our out over plan project ready set ship start the their this
that to up with work working all any as finish finished complete improve week weekly today tomorrow meeting
call mail email re fw fwd about your you we us i me""".split())


def telling(text: str) -> set[str]:
    """The words of a text that can tell what it is about: "paint", "paints" and "painting" are one."""
    plain = unicodedata.normalize("NFKD", text).casefold()
    plain = "".join(c for c in plain if not unicodedata.combining(c)).replace("'s", "").replace("’s", "")
    return {re.sub(r"(?<=\w{4})ing$|(?<=\w{2}[^s])s$", "", w) for w in re.findall(r"\w+", plain) if w not in _PLAIN}


def _names(text: str) -> set[str]:
    """The words written with a capital that do not open the text: the names in it."""
    return telling(" ".join(re.findall(r"(?<=\s)[A-Z]\w+", text)))


def priority_of(ctx: WorkingContext, text: str) -> int | None:
    """The rank (0 first) of the first priority this text is about. It shares a name with it, or half
    of the words that tell which one it is."""
    words = telling(text)
    for rank, priority in enumerate(ctx.priorities):
        wanted = telling(priority)
        shared = wanted & words
        if shared and (shared & _names(priority)
                       or (len(shared) * 2 >= len(wanted) and (len(shared) > 1 or not _names(priority)))):
            return rank
    return None


def noise_of(ctx: WorkingContext, text: str) -> str | None:
    """The noise entry whose words are all in this text."""
    words = telling(text)
    return next((entry for entry in ctx.noise if telling(entry) and telling(entry) <= words), None)


def is_person(person: str, name: str) -> bool:
    """Is `name`, as it came from outside, this person: it holds every part of the name the person gave."""
    return bool(telling(person)) and telling(person) <= telling(name)


def person_named(ctx: WorkingContext, name: str | None) -> Person | None:
    return next((p for p in ctx.people if name and is_person(p.name, name)), None)


def person_in(ctx: WorkingContext, text: str) -> Person | None:
    """The first person of the context a title names, by the full name or the first name alone."""
    words = set(re.findall(r"\w+", text))
    return next((p for p in ctx.people if p.name.split()[0] in words or telling(p.name) <= telling(text)), None)
