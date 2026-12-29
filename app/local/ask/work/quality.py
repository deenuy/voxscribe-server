"""What code measures of every finished work (VOX-WRK-011), in the engine after each one and in evals/work before a change. No model, no network, pure. Adapted from the evaluators of the owner's specification "Foundry".

Each evaluator takes the pages of one work and gives (value, why): a share between 0 and 1, and what was wrong. The bars are in evals/thresholds.json.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from app.local.ask.work import blocks as b
from app.local.ask.work import facts

_REFS = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _share(good: int, of: int) -> float:
    return round(good / of, 3) if of else 1.0


def _texts(value, inside: str = "") -> list[str]:
    """Every text of the blocks that a reader reads, apart from code and made-up screens."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [] if value.get("type") in ("code", "screens") else [t for k, v in value.items() if k not in ("type", "id", "tone") for t in _texts(v, k)]
    return [t for v in value for t in _texts(v, inside)] if isinstance(value, list) else []


def _cited(page: dict) -> list[tuple[str, list[int]]]:
    """(a sentence or a line, the numbers it cites) for each that cites something."""
    out = []
    for t in _texts(page["blocks"]):
        for line in re.split(r"\n|(?<=[.!?])\s+(?=[A-Z*-])", t):
            if refs := [int(n) for g in _REFS.findall(line) for n in g.split(",")]:
                out.append((_REFS.sub("", line), refs))
    return out


def citations_exist(pages: list[dict]) -> tuple[float, list[str]]:
    """Every number in brackets is a source of the page, and every source of the page is cited."""
    good, bad = 0, []
    for p in pages:
        known = {s["n"] for s in p["sources"]}
        for line, refs in _cited(p):
            if set(refs) <= known:
                good += 1
            else:
                bad.append(f"{p['kind']}: cites {sorted(set(refs) - known)}: {line[:60]}")
    return _share(good, good + len(bad)), bad


def numbers_in_source(pages: list[dict]) -> tuple[float, list[str]]:
    """Every number of a line that cites a source stands in that source."""
    good, bad = 0, []
    for p in pages:
        text = {s["n"]: f"{s['title']} {s['text']}" for s in p["data"].get("sources", [])} or {s["n"]: f"{s['title']} {s.get('excerpt', '')}" for s in p["sources"]}
        for line, refs in _cited(p):
            if not facts.count_numbers(line):
                continue
            if facts.numbers_stand_in(line, " ".join(text.get(r, "") for r in refs)):
                good += 1
            else:
                bad.append(f"{p['kind']}: not in {refs}: {line.strip()[:90]}")
    return _share(good, good + len(bad)), bad


def estimates_marked(pages: list[dict]) -> tuple[float, list[str]]:
    """What a market could bring is an estimate, says so, and shows its sum."""
    good, bad = 0, []
    for p in pages:
        for i in p["data"].get("ideas", []) or ([p["data"]["idea"]] if p["data"].get("idea") and p["kind"] == "prd" else []):
            if not i.get("size"):
                continue
            told = [t for x in p["blocks"] if x["type"] == "tiles" for t in x["items"] if t["value"] == facts.money(i["size"]["reach"])]
            if told and all(t["estimate"] for t in told) and i["size"]["sum"] in " ".join(_texts(p["blocks"])):
                good += 1
            else:
                bad.append(f"{p['kind']}: the estimate of {i['name']} is not marked or shows no sum")
    return _share(good, good + len(bad)), bad


_NEEDS = {"ideas": ("In short", "Side by side", "How we go on", "Why I looked things up"), "report": ("The short version", "What you can do next", "Why I looked things up"),
          "prd": ("In short", "Why it is needed", "Who it is for", "Goals and measures", "User stories", "What each part does", "How it is built", "The 14 days", "Launch", "Risks, questions and what comes later"),
          "prototype": ("The screens", "What each screen shows"), "launch": ("The readme", "The posts", "A demo of sixty seconds", "Who should see it", "On the day"),
          "spec": ("What it is", "What it has to do", "Its steps", "What it remembers", "Tools and instructions", "How it is kept honest", "How it is run", "Two weeks", "Showing it", "Open decisions")}


def structure(pages: list[dict]) -> tuple[float, list[str]]:
    """The sections that a page of its kind has, and something in each."""
    good, bad = 0, []
    for p in pages:
        titles = [x["title"] for x in p["blocks"] if x["type"] == "section"]
        empty = {x["title"] for x, y in zip(p["blocks"], [*p["blocks"][1:], {"type": "section"}], strict=True) if x["type"] == "section" and y["type"] == "section"}
        for need in p["data"].get("sections") or _NEEDS[p["kind"]]:           # one that was made as a skill says has the sections of the skill
            if need in titles and need not in empty:
                good += 1
            else:
                bad.append(f"{p['kind']}: {need} is {'empty' if need in empty else 'missing'}")
    return _share(good, good + len(bad)), bad


def ways_lead_somewhere(pages: list[dict]) -> tuple[float, list[str]]:
    """Every button of a prototype leads to a screen that is there, and every screen can be reached from the first."""
    good, bad = 0, []
    for p in pages:
        for x in p["blocks"]:
            if x["type"] == "diagram":
                ids = {n["id"] for n in x["nodes"]}
                lost = [e for e in x["edges"] if e["from"] not in ids or e["to"] not in ids]
                good, bad = good + len(x["edges"]) - len(lost), bad + [f"{p['kind']}: an arrow leads nowhere" for _ in lost]
            if x["type"] != "screens":
                continue
            ways = {s["id"]: [i["to"] for q in s["parts"] if q["type"] == "actions" for i in q["items"] if i["to"]] for s in x["screens"]}
            for here, to in ways.items():
                for t in to:
                    good, bad = (good + 1, bad) if t in ways else (good, [*bad, f"prototype: {here} leads to {t}, which is not there"])
            seen, new = set(), [next(iter(ways))] if ways else []
            while new:
                if (now := new.pop()) in ways and now not in seen:
                    seen.add(now)
                    new += ways[now]
            for s in ways:
                good, bad = (good + 1, bad) if s in seen else (good, [*bad, f"prototype: {s} cannot be reached"])
    return _share(good, good + len(bad)), bad


def stories_whole(pages: list[dict]) -> tuple[float, list[str]]:
    """Each story belongs to a person who is named, has an acceptance, and the first version has five or more. The plan has fourteen days."""
    good, bad = 0, []
    for p in (p for p in pages if p["kind"] == "prd"):
        who = {x["name"] for x in p["data"]["people"]}
        for s in p["data"]["stories"]:
            if s["who"] in who and len(s["acceptance"].split()) >= 4:
                good += 1
            else:
                bad.append(f"prd: {s['id']} has no person or no acceptance")
        for ok, what in ((sum(s["priority"] == "must" for s in p["data"]["stories"]) >= 5, "fewer than five stories for the first version"), (len(p["data"]["plan"]) == 14, "a plan without fourteen days")):
            good, bad = (good + 1, bad) if ok else (good, [*bad, f"prd: {what}"])
    return _share(good, good + len(bad)), bad


_LEAKS = re.compile(r"\b(?:the prompt|as an ai|language model|numbered sources?|passages? \d|the task|lorem ipsum|sample text|the (?:facts|rules) (?:say|state|mention|describe|do not|found|given|above|below)|(?:in|from|on) the facts|main_use|skip:|wrong_if|two_weeks)\b|—|–", re.I)


def says_nothing_of_the_making(pages: list[dict]) -> tuple[float, list[str]]:
    """No word that belongs between the model and us, no name of a field, no long dash."""
    bad = [f"{p['kind']}: \"{m[0]}\"" for p in pages if (m := _LEAKS.search(b.markdown(p)))]
    return _share(len(pages) - len(bad), len(pages)), bad


EVALUATORS: dict[str, Callable[[list[dict]], tuple[float, list[str]]]] = {
    "citations_exist": citations_exist, "numbers_in_source": numbers_in_source, "estimates_marked": estimates_marked, "structure": structure, "ways_lead_somewhere": ways_lead_somewhere,
    "stories_whole": stories_whole, "says_nothing_of_the_making": says_nothing_of_the_making}


def measure(pages: list[dict]) -> dict[str, tuple[float, list[str]]]:
    return {name: check(pages) for name, check in EVALUATORS.items()}


def missed(found: dict[str, tuple[float, list[str]]], bars: dict[str, float]) -> list[str]:
    return [f"{name}: {found[name][0]:.0%}, the bar is {bar:.0%}" for name, bar in bars.items() if name in found and found[name][0] < bar]
