"""What the records have about an interview, by rule (VOX-JDG-004 item 3). The first version of "help me prepare".

The words of the title that name somebody are compared with open promises, with what the person asked to have remembered,
and with recordings. Each sentence comes from a record. What was looked at and had nothing is named in one sentence, and
nothing is said about anything that was not looked at. No model takes part, and nothing is written.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.local.chief_of_staff.commitments import I_OWE, Commitments
from app.local.memory_store.recall import spoken, to_the_person
from app.local.memory_store.store import MemoryStore
from app.local.occasions.store import Occasion
from app.local.voice import spoken_time as st

ALOUD = 3                       # things said by voice, the entry not counted
PROMISES, TOLD, RECORDINGS = "your open promises", "what you told me to remember", "your recordings"
NO_NAME = "Its title doesn't say who it is with, so I can't tell what belongs to it."

_WORD = re.compile(r"[^\W\d_][\w'&.-]*")
# Words of a title that name nobody.
_COMMON = frozenset("""a an and at about by for from in of on or the to via with your my our call calls chat meeting meet video phone zoom teams
 google hangout online remote onsite on-site site interview interviews interviewing interviewer screen screening round final first second third next
 technical tech hiring manager recruiter hr panel debrief prep mock intro introduction discussion session part day time job role position
 candidate candidates training feedback re fwd""".split())


@dataclass(frozen=True)
class Preparation:
    entry: str                          # the entry itself, in one sentence
    found: tuple[tuple[str, str], ...]  # (where it is from, the sentence)
    missing: str | None                 # what was looked at and had nothing

    def aloud(self) -> list[str]:
        said = [text for _, text in self.found[:ALOUD]]
        more = ["The rest is in the app."] if len(self.found) > ALOUD else []
        return [self.entry, *said, *more, *([self.missing] if self.missing else [])]


def names_in(title: str) -> list[str]:
    """The words of a title that name a person or a firm."""
    return [w for w in (m.group(0).strip(".'-&") for m in _WORD.finditer(title)) if len(w) > 1 and w.casefold() not in _COMMON]


async def prepare(app, x: Occasion, title: str | None, tz) -> Preparation:
    begins, ends = st.say_clock(x.starts_at, tz=tz), st.say_clock(x.ends_at, tz=tz)
    entry = f'It\'s "{title}", from {begins} to {ends}.' if title else f"It's from {begins} to {ends}."
    names = names_in(title or "")
    if not names:
        return Preparation(entry, (), NO_NAME)
    name = " ".join(names)
    looked = {PROMISES: await _promises(app, names), TOLD: await _told(app, name), RECORDINGS: await _recordings(app, names, name)}
    nothing = [where for where, found in looked.items() if not found]
    return Preparation(entry, tuple((where, text) for where, found in looked.items() for text in found),
                       f"I found nothing about it in {_list(nothing)}." if nothing else None)


def _list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


async def _promises(app, names: list[str]) -> list[str]:
    found = []
    for c in await Commitments.for_app(app).in_force():
        about = f"{c.what} {c.person or ''}".casefold()
        if all(re.search(rf"\b{re.escape(n.casefold())}\b", about) for n in names):
            found.append(f"You promised to {to_the_person(c.what)}, and that is still open." if c.direction == I_OWE
                         else f"You are waiting for {to_the_person(c.what)}{f' from {c.person}' if c.person else ''}.")
    return found


async def _told(app, name: str) -> list[str]:
    store = MemoryStore.for_app(app)
    words = await store.lexemes(name)
    return [spoken(i) for i in await store.stated(words, all_words=True)] if words else []


async def _recordings(app, names: list[str], name: str) -> list[str]:
    where = " AND ".join(["(m.title || ' ' || COALESCE(said.words, '')) ~* %s"] * len(names))
    async with app.state.store.pool.connection() as conn:
        ((count,),) = await (await conn.execute(
            "SELECT count(*) FROM meetings m LEFT JOIN LATERAL (SELECT string_agg(text, ' ') AS words FROM transcript_segments"
            f" WHERE meeting_id = m.id) said ON TRUE WHERE m.origin IS DISTINCT FROM 'wake' AND {where}",
            [rf"\m{re.escape(n)}\M" for n in names])).fetchall()
    if not count:
        return []
    return [f"One recording mentions {name}." if count == 1 else f"{st.number_words(count).capitalize()} recordings mention {name}."]
