"""How a skill is written (VOX-SKL-002): Markdown with a head, that a person can read and change.

    ---
    title: Company research
    description: What a company does, what it costs, who else does it, and what to do next.
    when: [research the company, company profile]      words of a request that ask for it
    asks: Which company shall I look into?             said when the request names nothing to work on
    research: product | company | none                 what is looked up first
    prototype: yes                                     clickable screens after the page
    ---
    Rules for every part, in sentences.

    ## A section
    ### A part of it                                   only where a section has several
    shape: table                                       see SHAPES
    columns: Risk | Likelihood | Answer
    rows: 4 to 6
    facts: risks, competitors                          kinds of what was found that go in, and that it has to cite
    uses: A section                                    what was written before that goes in
    What to write, in sentences.

Only the lines that stand right under a heading are read as settings. All else is told to the model as the person wrote it. A skill that cannot be done is refused with
a sentence that says what to change, when it is stored and not in the middle of a work.
"""
from __future__ import annotations

import re
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

MOST_CHARS, MOST_PARTS = 40_000, 48
# What a part is made as. The first four are filled in by the model from the words of the skill; the others have steps of their own.
FREE = ("text", "bullets", "table", "script")
SHAPES = (*FREE, "diagram", "people", "stories", "days", "market", "rivals", "decisions", "tasks")
# Kinds of facts, as somebody would call them -> the kinds of claims of the research (schema.py ClaimType)
FACTS = {"problem": ("problem_stat",), "why now": ("shift",), "funding": ("funded_firm",), "investors": ("investor_request",), "market": ("market_size",), "competitors": ("competitor",),
         "pricing": ("pricing",), "risks": ("risk_signal",), "found": ("statement",)}
FACTS["all"] = tuple(t for kinds in FACTS.values() for t in kinds)
_ROWS = {"text": (1, 3), "bullets": (3, 6), "table": (3, 8), "script": (5, 7), "decisions": (3, 6), "tasks": (4, 7)}
_SETTINGS = ("shape", "columns", "rows", "facts", "uses", "search", "ours")


class SkillFault(ValueError):
    """What is wrong with it, as a sentence for the person who wrote it."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Part(_Strict):
    section: str
    title: str                          # empty: the section has only this one
    shape: Literal["text", "bullets", "table", "script", "diagram", "people", "stories", "days", "market", "rivals", "decisions", "tasks"] = "text"
    columns: tuple[str, ...] = ()
    rows: tuple[int, int] = (1, 3)
    facts: tuple[str, ...] = ()
    uses: tuple[str, ...] = ()
    search: tuple[str, ...] = ()        # words to look for it, for a skill that researches a company
    ours: bool = False                  # its numbers are proposals of ours, and are called so
    says: str = ""

    @property
    def name(self) -> str:
        return self.title or self.section


class Skill(_Strict):
    name: str                           # of its folder or row, made from the title
    title: str = Field(min_length=3, max_length=60)
    description: str = Field(min_length=10, max_length=300)
    when: tuple[str, ...] = Field((), max_length=12)
    asks: str = Field("What shall I work on?", max_length=160)
    research: Literal["product", "company", "none"] = "none"
    prototype: bool = False
    minutes: int = Field(15, ge=1, le=120)
    rules: str = Field("", max_length=4_000)
    parts: tuple[Part, ...] = Field(min_length=1, max_length=MOST_PARTS)

    @model_validator(mode="after")
    def _can_be_done(self) -> Skill:
        shapes, before = [p.shape for p in self.parts], set()
        if len({(p.section, p.title) for p in self.parts}) < len(self.parts):
            raise SkillFault("Two parts have the same heading. Give each its own.")
        for p in self.parts:
            for u in p.uses:
                if u.casefold() not in before and not (u.casefold() == "screens" and self.prototype and "stories" in shapes[:self.parts.index(p)]):
                    raise SkillFault(f"\"{p.name}\" uses \"{u}\", which is not written before it.")
            before |= {p.section.casefold(), p.title.casefold()} - {""}
            if p.facts and self.research == "none":
                raise SkillFault(f"\"{p.name}\" needs facts, and this skill looks nothing up. Set research to product or company.")
            if p.search and self.research != "company":
                raise SkillFault(f"\"{p.name}\" has words to search for. That works with research: company.")
            if p.shape in ("market", "rivals") and self.research != "product":
                raise SkillFault(f"\"{p.name}\" shows the {p.shape} that was found. That works with research: product.")
        for one in ("people", "stories", "days"):
            if shapes.count(one) > 1:
                raise SkillFault(f"Only one part can have the shape {one}.")
        if any(x in shapes for x in ("people", "stories", "days")) and self.research != "product":
            raise SkillFault("The shapes people, stories and days are about a product. They work with research: product.")
        if "stories" in shapes and "people" not in shapes[:shapes.index("stories")]:
            raise SkillFault("The stories belong to people, so a part with the shape people comes before them.")
        if self.prototype and "stories" not in shapes:
            raise SkillFault("A prototype shows the stories, so it needs a part with the shape stories.")
        if self.research == "company" and not any(p.search for p in self.parts):
            raise SkillFault("Nothing says what to look up. Give at least one part a line such as \"search: {subject} pricing {year}\".")
        return self


def name_of(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:60]


def parse(text: str) -> Skill:
    """Raises SkillFault."""
    if len(text) > MOST_CHARS:
        raise SkillFault(f"This is longer than {MOST_CHARS:,} characters. Shorten it, or make two skills of it.")
    m = re.match(r"\s*---\s*\n(.*?)\n---\s*(?:\n|$)(.*)", text.replace("\r\n", "\n").replace("\x00", ""), re.S)
    if m is None:
        raise SkillFault("It begins with a head between two lines of ---, with at least title and description.")
    try:
        head = yaml.safe_load(m[1])
    except yaml.YAMLError:
        raise SkillFault("The head between the lines of --- cannot be read. Each line is a name, a colon and a value.") from None
    if not isinstance(head, dict) or not isinstance(head.get("title"), str) or not name_of(head["title"]):
        raise SkillFault("The head has no title.")
    if unknown := sorted(str(k) for k in head if k not in {"title", "description", "when", "asks", "research", "prototype", "minutes"}):
        raise SkillFault(f"The head has a line that means nothing here: {unknown[0]}.")
    if isinstance(head.get("when"), str):
        head["when"] = head["when"].split(",")
    if isinstance(head.get("when"), list):
        head["when"] = tuple(" ".join(str(w).split()) for w in head["when"] if len(str(w).split()) > 1)       # one word would catch every request
    rules, parts = _parts(m[2])
    try:
        return Skill(name=name_of(head["title"]), rules=rules, parts=tuple(parts), **head)
    except SkillFault:
        raise
    except ValidationError as exc:
        raise SkillFault(_told(exc)) from None


def _told(exc: ValidationError) -> str:
    first = exc.errors()[0]
    if isinstance(cause := (first.get("ctx") or {}).get("error"), SkillFault):
        return str(cause)
    if first["loc"][:1] == ("parts",):
        return "It has no part to write. Add a heading that begins with ##, and say under it what to write." if first["type"] == "too_short" else f"It has more than {MOST_PARTS} parts." if first["type"] == "too_long" else "One of its parts cannot be read."
    return f"The line \"{first['loc'][0]}\" of the head does not fit: {first['msg'].lower()}."


def _parts(body: str) -> tuple[str, list[Part]]:
    rules, *sections = re.split(r"^##(?!#)[ \t]*", body, flags=re.M)
    out = []
    for s in sections:
        head, _, rest = s.partition("\n")
        section, (intro, *subs) = _heading(head), re.split(r"^###[ \t]*", rest, flags=re.M)
        if not section:
            raise SkillFault("One heading has no words.")
        if intro.strip() or not subs:
            out.append(_part(section, "", intro))
        for x in subs:
            title, _, says = x.partition("\n")
            out.append(_part(section, _heading(title), says))
    return rules.strip(), out


def _heading(line: str) -> str:
    return " ".join(line.strip(" #*").split())[:80]


def _part(section: str, title: str, body: str) -> Part:
    at, lines, given = title or section, body.strip("\n").split("\n"), {}
    while lines and (m := re.match(rf"\s*({'|'.join(_SETTINGS)})\s*:\s*(.+?)\s*$", lines[0], re.I)):
        given[m[1].lower()] = m[2]
        lines.pop(0)
    shape = given.get("shape", "bullets" if "facts" in given or "search" in given else "text").lower()
    if shape not in SHAPES:
        raise SkillFault(f"\"{at}\" has the shape {shape}, which there is not. There are: {', '.join(SHAPES)}.")
    columns = tuple(c.strip() for c in given.get("columns", "").split("|") if c.strip())
    if shape == "table" and not 2 <= len(columns) <= 7:
        raise SkillFault(f"\"{at}\" is a table and needs two to seven columns, such as \"columns: Risk | Answer\".")
    facts = tuple(f.strip().lower() for f in given.get("facts", "").split(",") if f.strip())
    if unknown := [f for f in facts if f not in FACTS]:
        raise SkillFault(f"\"{at}\" asks for facts on \"{unknown[0]}\". There are: {', '.join(FACTS)}.")
    says = "\n".join(lines).strip()
    if not says and shape not in ("table", "people", "stories", "days", "market", "rivals"):
        raise SkillFault(f"\"{at}\" does not say what to write.")
    return Part(section=section, title=title, shape=shape, columns=columns, rows=_rows(at, given.get("rows"), _ROWS.get(shape, (1, 1))), facts=facts, uses=tuple(u.strip() for u in given.get("uses", "").split(",") if u.strip()),
                search=tuple(w.strip()[:120] for w in given.get("search", "").split("|") if w.strip())[:2], ours=given.get("ours", "").lower() in ("yes", "true"), says=says[:2_500])


def _rows(at: str, words: str | None, usual: tuple[int, int]) -> tuple[int, int]:
    if words is None:
        return usual
    n = [int(x) for x in re.findall(r"\d+", words)]
    if len(n) not in (1, 2) or not 1 <= n[0] <= n[-1] <= 14:
        raise SkillFault(f"\"{at}\": rows is a number up to 14, or two such as \"4 to 6\".")
    return n[0], n[-1]
