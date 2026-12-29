"""How a skill is written (VOX-SKL-002): Markdown with a head, that a person can read and change.

    ---
    title: Company research
    description: What a company does, what it costs, who else does it, and what to do next.
    when: [research the company, company profile]      words of a request that ask for it
    asks: Which company shall I look into?             said when the request names nothing to work on
    research: product | company | topic | none         what is looked up first
    page: spec                                         the page is a build specification, and no report
    revise: yes                                        the person can ask for a change of the finished page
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
    each: First | Second                               what stands in the first column of a table, in this order. The model fills in the rest
    ids: EC                                            its rows are numbered EC-01, EC-02 ...
    filter: Domain                                     the table can be narrowed by this column
    files: yes                                         what the files say that were added to the request goes in
    What to write, in sentences.

A table can have its rows written out under its settings, as lines "| First | Known | ? |". What is known stands on the page as it is, and only a ? is filled in by the model.

The shape "as is" puts the words of the skill on the page as they stand: text, code between lines of ```, and a picture between ```flow and ```, with a line
"name (kind): what it does" for each box and "name -> other: label" for each arrow. {system} becomes the name of what the work is about. A column that is called Status
holds one of STATUS, and "Exists" stands there only when a file that was added has the word that shows it.

A skill of the open standard (https://agentskills.io/specification), as Claude, ChatGPT, Codex and Perplexity have them, is one as well: its head has a name and a description
and no title, and its text is free. It says how something is done and not which parts a page has. So the parts are worked out for each request (recipes/skill.py), and
`guide` holds its words.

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
FREE = ("text", "bullets", "table", "script", "tiles")
SHAPES = (*FREE, "as is", "diagram", "people", "stories", "days", "market", "rivals", "decisions", "tasks")
# Kinds of facts, as somebody would call them -> the kinds of claims of the research (schema.py ClaimType)
FACTS = {"problem": ("problem_stat",), "why now": ("shift",), "funding": ("funded_firm",), "investors": ("investor_request",), "market": ("market_size",), "competitors": ("competitor",),
         "pricing": ("pricing",), "risks": ("risk_signal",), "found": ("statement",)}
FACTS["all"] = tuple(t for kinds in FACTS.values() for t in kinds)
STATUS = ("Exists", "Partly exists", "New", "Check repo")
BOXES = ("person", "step", "store", "gate")
_ROWS = {"tiles": (4, 4), "diagram": (5, 8), "text": (1, 3), "bullets": (3, 6), "table": (3, 8), "script": (5, 7), "decisions": (3, 6), "tasks": (4, 7)}
_SETTINGS = ("shape", "columns", "rows", "facts", "uses", "search", "ours", "each", "ids", "filter", "files")


class SkillFault(ValueError):
    """What is wrong with it, as a sentence for the person who wrote it."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Part(_Strict):
    section: str
    title: str                          # empty: the section has only this one
    shape: Literal["text", "bullets", "table", "script", "tiles", "as is", "diagram", "people", "stories", "days", "market", "rivals", "decisions", "tasks"] = "text"
    columns: tuple[str, ...] = ()
    rows: tuple[int, int] = (1, 3)
    facts: tuple[str, ...] = ()
    uses: tuple[str, ...] = ()
    search: tuple[str, ...] = ()        # words to look for it, for a skill that researches a company
    ours: bool = False                  # its numbers are proposals of ours, and are called so
    each: tuple[str, ...] = ()
    given: tuple[tuple[str, ...], ...] = ()     # rows that are written out; "?" is for the model
    ids: str = ""
    filter: str = ""
    files: bool = False
    says: str = ""

    @property
    def name(self) -> str:
        return self.title or self.section


class Skill(_Strict):
    name: str                           # of its folder or row, made from the title
    title: str = Field(min_length=2, max_length=64)
    description: str = Field(min_length=10, max_length=1_024)
    when: tuple[str, ...] = Field((), max_length=12)
    asks: str = Field("What shall I work on?", max_length=160)
    research: Literal["product", "company", "topic", "none"] = "none"
    prototype: bool = False
    revise: bool = False
    page: Literal["report", "spec"] = "report"
    minutes: int = Field(15, ge=1, le=120)
    rules: str = Field("", max_length=4_000)
    parts: tuple[Part, ...] = Field(max_length=MOST_PARTS)
    guide: str = ""                     # the words of a skill of the open standard
    tools: str = ""                     # what that one asks for, and does not get here

    @model_validator(mode="after")
    def _can_be_done(self) -> Skill:
        if not self.parts and not self.guide:
            raise SkillFault("It has no part to write. Add a heading that begins with ##, and say under it what to write.")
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
            if p.search and self.research not in ("company", "topic"):
                raise SkillFault(f"\"{p.name}\" has words to search for. That works with research: company or research: topic.")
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
        if self.research in ("company", "topic") and not self.guide and not any(p.search for p in self.parts):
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
    if isinstance(head, dict) and "title" not in head and isinstance(head.get("name"), str) and "description" in head:
        return _guide(head, m[2])
    if not isinstance(head, dict) or not isinstance(head.get("title"), str) or not name_of(head["title"]):
        raise SkillFault("The head has no title.")
    if unknown := sorted(str(k) for k in head if k not in {"name", "title", "description", "when", "asks", "research", "prototype", "minutes", "page", "revise"}):
        raise SkillFault(f"The head has a line that means nothing here: {unknown[0]}.")
    if isinstance(head.get("when"), str):
        head["when"] = head["when"].split(",")
    if isinstance(head.get("when"), list):
        head["when"] = tuple(" ".join(str(w).split()) for w in head["when"] if len(str(w).split()) > 1)       # one word would catch every request
    rules, parts = _parts(m[2])
    try:
        return Skill(rules=rules, parts=tuple(parts), **(head | {"name": name_of(head["title"])}))
    except SkillFault:
        raise
    except ValidationError as exc:
        raise SkillFault(_told(exc)) from None


def _guide(head: dict, body: str) -> Skill:
    """One of the open standard. What its head says beside name and description means nothing here, and is no fault."""
    name, about = head["name"].strip(), " ".join(str(head["description"]).split())
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
        raise SkillFault("Its name has to be small letters, numbers and single hyphens, such as my-skill, and at most 64 characters.")
    if not 1 <= len(about) <= 1_024:
        raise SkillFault("Its description has to have 1 to 1,024 characters.")
    if not body.strip():
        raise SkillFault("There is nothing under its head, so it does not say how anything is done.")
    title, tools = name.replace("-", " "), head.get("allowed-tools") or head.get("allowed_tools") or ""
    return Skill(name=name[:64], title=title[:1].upper() + title[1:], description=about if len(about) >= 10 else f"What {title} says.", asks="What shall I use this skill for?", research="topic", page="report", revise=False, minutes=15,
                 parts=(), guide=body.strip(), tools=" ".join(map(str, tools)) if isinstance(tools, list) else str(tools))


def _told(exc: ValidationError) -> str:
    first = exc.errors()[0]
    if isinstance(cause := (first.get("ctx") or {}).get("error"), SkillFault):
        return str(cause)
    if first["loc"][:1] == ("parts",):
        return f"It has more than {MOST_PARTS} parts." if first["type"] == "too_long" else "One of its parts cannot be read."
    return f"The line \"{first['loc'][0]}\" of the head does not fit: {first['msg'].lower()}."


def _parts(body: str) -> tuple[str, list[Part]]:
    # A line of code that begins with ## is no heading.
    code = []
    body = re.sub(r"^```.*?^```[ \t]*$", lambda m: code.append(m[0]) or f"\x00{len(code) - 1}\x00", body, flags=re.M | re.S)
    whole = lambda t: re.sub(r"\x00(\d+)\x00", lambda m: code[int(m[1])], t)          # noqa: E731
    rules, *sections = re.split(r"^##(?!#)[ \t]*", body, flags=re.M)
    out = []
    for s in sections:
        head, _, rest = s.partition("\n")
        section, (intro, *subs) = _heading(head), re.split(r"^###[ \t]*", rest, flags=re.M)
        if not section:
            raise SkillFault("One heading has no words.")
        if intro.strip() or not subs:
            out.append(_part(section, "", whole(intro)))
        for x in subs:
            title, _, says = x.partition("\n")
            out.append(_part(section, _heading(title), whole(says)))
    return whole(rules).strip(), out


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
    written = tuple(tuple(c.strip() for c in x.strip().strip("|").split("|")) for x in lines if x.lstrip().startswith("|")) if shape == "table" else ()
    if written:
        lines = [x for x in lines if not x.lstrip().startswith("|")]
        if wrong := next((r for r in written if len(r) != len(columns)), None):
            raise SkillFault(f"\"{at}\": the row \"{wrong[0][:40]}\" has {len(wrong)} cells, and the table has {len(columns)} columns.")
        if len(written) > 24:
            raise SkillFault(f"\"{at}\" has more than 24 rows written out.")
    each = tuple(x.strip() for x in given.get("each", "").split("|") if x.strip())
    if each and (shape not in ("table", "diagram") or len(each) > 16):
        raise SkillFault(f"\"{at}\": each names up to sixteen rows of a table or boxes of a diagram.")
    if (wanted := given.get("filter", "")) and wanted not in columns:
        raise SkillFault(f"\"{at}\" is narrowed by \"{wanted}\", which is none of its columns.")
    if shape == "as is":
        for f in re.findall(r"^```flow\s*\n(.*?)^```", "\n".join(lines), re.M | re.S):
            flow(f, at)
    facts = tuple(f.strip().lower() for f in given.get("facts", "").split(",") if f.strip())
    if unknown := [f for f in facts if f not in FACTS]:
        raise SkillFault(f"\"{at}\" asks for facts on \"{unknown[0]}\". There are: {', '.join(FACTS)}.")
    says = "\n".join(x for x in lines if not (shape == "table" and x.lstrip().startswith("|"))).strip()
    if not says and shape not in ("table", "people", "stories", "days", "market", "rivals"):
        raise SkillFault(f"\"{at}\" does not say what to write.")
    return Part(section=section, title=title, shape=shape, columns=columns, rows=_rows(at, given.get("rows"), _ROWS.get(shape, (1, 1)) if not each else (len(each), len(each))), facts=facts, uses=tuple(u.strip() for u in given.get("uses", "").split(",") if u.strip()),
                search=tuple(w.strip()[:120] for w in given.get("search", "").split("|") if w.strip())[:2], ours=given.get("ours", "").lower() in ("yes", "true"), each=each, given=written, ids=given.get("ids", "")[:6], filter=wanted, files=given.get("files", "").lower() in ("yes", "true"),
                says=says[:12_000 if shape == "as is" else 2_500])


def flow(words: str, at: str) -> tuple[list[dict], list[dict]]:
    """The boxes and arrows of a picture that is written out. Raises SkillFault for a line that is neither, and for an arrow to a box that is not there."""
    boxes, arrows = [], []
    for line in filter(None, (x.strip() for x in words.splitlines())):
        if m := re.fullmatch(r"([\w ]+?)\s*->\s*([\w ]+?)\s*(?::\s*(.+))?", line):
            arrows.append({"from": m[1], "to": m[2], "label": (m[3] or "")[:40]})
        elif (m := re.fullmatch(r"([\w ]+?)\s*(?:\((\w+)\))?\s*:\s*(.+)", line)) and (m[2] or "step") in BOXES:
            boxes.append({"id": m[1], "title": m[1], "text": m[3][:120], "kind": m[2] or "step"})
        else:
            raise SkillFault(f"\"{at}\": this line of the picture is no box and no arrow: {line[:60]}")
    names = {x["id"] for x in boxes}
    if lost := next((x for a in arrows for x in (a["from"], a["to"]) if x not in names), None):
        raise SkillFault(f"\"{at}\": an arrow of the picture names \"{lost}\", and there is no such box.")
    return boxes, arrows


def _rows(at: str, words: str | None, usual: tuple[int, int]) -> tuple[int, int]:
    if words is None:
        return usual
    n = [int(x) for x in re.findall(r"\d+", words)]
    if len(n) not in (1, 2) or not 1 <= n[0] <= n[-1] <= 16:
        raise SkillFault(f"\"{at}\": rows is a number up to 16, or two such as \"4 to 6\".")
    return n[0], n[-1]
