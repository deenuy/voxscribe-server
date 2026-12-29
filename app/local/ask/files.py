"""Files a question was asked with: looked in first, whoever would have made the plan.

The person added them to this question, so code puts them in front and a model has no say in it. The rest of what is
connected is looked in afterwards for a part that the files do not cover, unless the question is about the file itself
("sum this up"), which nothing else can answer. What the person named or chose beside the files is looked in with them.

What stands in a file is a passage like any other: it is given to a model as text to cite, it plans nothing, and the
tools that a plan may use only read.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from app.local.errors import EngineError, NotFoundError

SOURCE = "files"                    # the source of the tool that looks in them
MARK = "file:"                      # how a run's `asked_of` names one
MOST = 10                           # with one question
_ABOUT_IT = re.compile(r"\b(?:this|these|the|that|attached|both|my)\s+(?:attached\s+|two\s+)?(?:files?|documents?|pdfs?|reports?|pages?|papers?|letters?|texts?|sheets?|tables?|notes?|contracts?)\b"
                       r"|\bsummar|\bsum (?:it|this|them|these)\b|\b(?:main|key) (?:points?|ideas?|takeaways?)\b|\bwhat(?:'s| is| does| do| are)\s+(?:in\s+)?(?:this|it|these|they)\b", re.I)


def about_it(question: str) -> bool:
    """Whether the question is about the file and not about something in it. Then its words need not stand in the file."""
    return _ABOUT_IT.search(question) is not None


async def ready(pool, ids: Sequence[str]) -> tuple[str, ...]:
    """The files, once each. NotFoundError for one that is not there, `file_not_ready` for one that cannot be searched yet."""
    ids = tuple(dict.fromkeys(ids))
    if not ids:
        return ()
    async with pool.connection() as conn:
        rows = await (await conn.execute("SELECT id, status FROM sources WHERE id = ANY(%s)", (list(ids),))).fetchall()
    if len(rows) < len(ids):
        raise NotFoundError("one of the files is not there any more")
    if any(status != "ready" for _, status in rows):
        raise EngineError("file_not_ready", "one of the files was not read yet, or could not be read", 409)
    return ids


def plan(d, question: str, empty: dict) -> dict:
    """The plan of a question with files. `empty` is a plan with nothing in it (nodes.plan)."""
    # Here and not above: the tool that looks in the files is one of those that rules.py names.
    from app.local.ask import rules
    from app.local.ask.tools import TOOLS
    from app.local.ask.tools.base import Call

    n, usable = len(d.look.files), d.survey.usable()
    it = about_it(question)
    parts = [(question, question)] if it else rules.parts(question) or [(question, question)]
    calls = [Call(tool="search_files", why=f"look for {part}"[:300], query=words[:300]) for part, words in parts]
    # A place of the project's memory costs nothing and is looked at in every session of it.
    beside = [t for t in usable if TOOLS[t].beside]
    wanted = d.survey.only or {s.id for s in d.survey.named(question)}
    beside += [t for t in usable if TOOLS[t].source in wanted and not TOOLS[t].alone and not TOOLS[t].beside and t != "read_pages"][:3]
    calls += [Call(tool=t, why="look there too", query=question[:300]) for t in beside]
    for s in d.survey.sources:
        if s.id in wanted and not s.usable:
            d.tell(s.notice())
    d.counted = {"of": "code", "items": n}
    d.step("plan", "Looking in the file you added first" if n == 1 else f"Looking in the {n} files you added first", parts=[p for p, _ in parts])
    return {**empty, "simple": it, "parts": [p for p, _ in parts], "calls": calls}
