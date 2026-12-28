"""What a model writes in its steps, read into the shapes of state.py.

A model writes 13 to 30 words a second here, so JSON with its names of fields was most of the time of a step: a plan
of 200 tokens took 15 seconds. A plan is now a few short lines. A line that cannot be read is left out; when nothing
can be read, ValueError says so and the step does what it does when the model fails.
"""
from __future__ import annotations

import re

from app.local.ask.state import PartSeen, Plan, Verdict
from app.local.ask.tools.base import Call

_BY_NUMBER = ("read_pages", "get_outline")          # their words are a book's number, and pages
_NUMBERED = re.compile(r"^\W*(?:part|claim)?\s*(\d{1,2})\s*[.):|-]*\s*(yes|no)\b[\s:.,|-]*(.*)$", re.I)


def _lines(text: str) -> list[str]:
    return [line for x in text.replace("```", "\n").splitlines() if (line := x.strip().strip("*").strip())]


def plan(text: str, question: str) -> Plan:
    asked, calls, parts, elsewhere, changes = question, [], [], [], False
    for line in _lines(text):
        line = re.sub(r"^(?:[-*]|\d[.)])\s+", "", line)
        head, _, rest = line.partition(":")
        if head.upper() == "Q" and len(rest.split()) > 1:
            asked = rest.strip()[:2000]
        elif head.upper() == "ELSEWHERE" and rest.strip():
            elsewhere.append(rest.strip())
        elif line.rstrip(".").upper() == "CHANGE":
            changes = True
        elif "|" in line and len(calls) < 4:
            tool, words, part = ([x.strip().strip("\"'`") for x in line.split("|")] + ["", ""])[:3]
            tool = re.sub(r"^tool\s*:?\s*", "", tool)
            if not re.fullmatch(r"[a-z_]{3,60}", tool):
                continue
            part = part or words or asked
            number = [int(n) for n in re.findall(r"\d+", words)] if tool in _BY_NUMBER else []
            calls.append(Call(tool=tool, query="" if number else words[:300], why=f"look for {part}"[:300],
                              **dict(zip(("document_id", "start_page", "end_page"), number, strict=False))))
            for one in filter(None, (p.strip()[:200] for p in part.split(";"))):
                if one.casefold() not in {p.casefold() for p in parts} and len(parts) < 5:
                    parts.append(one)
    if not calls and not elsewhere and not changes:
        raise ValueError("no plan in these lines")
    return Plan.model_construct(question=asked, simple=False, parts=parts or [asked], calls=calls, elsewhere=elsewhere[:3], changes=changes)


def parts_seen(text: str, asked: list[int]) -> dict[int, PartSeen]:
    """For each part that the model spoke of; `asked` are their numbers, counted from 1."""
    found = {}
    for line in _lines(text):
        if (m := _NUMBERED.match(line)) and (n := int(m[1])) in asked:
            yes = m[2].lower() == "yes"
            found[n] = PartSeen(part=n, covered=yes, passages=[int(x) for x in re.findall(r"\d{1,2}", m[3])][:14] if yes else [], search="" if yes else m[3].strip(" .\"'")[:300])
    if not found:
        raise ValueError("no part in these lines")
    return found


def verdicts(text: str) -> dict[int, Verdict]:
    return {int(m[1]): Verdict(claim=int(m[1]), supported=m[2].lower() == "yes", reason=m[3].strip()[:160]) for line in _lines(text) if (m := _NUMBERED.match(line))}


def questions(text: str) -> list[str]:
    return [q for line in _lines(text) if (q := re.sub(r"^(?:[-*]|\d[.)])\s+", "", line).strip("\"")).endswith("?")]
