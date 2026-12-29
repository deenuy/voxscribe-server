"""A page as blocks that the app draws, and as Markdown to copy (VOX-WRK-005). The blocks are plain data: a text is Markdown of the light kind and may cite [3]."""
from __future__ import annotations

import re


def section(title: str) -> dict:
    return {"type": "section", "id": re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60], "title": title}


def sub(title: str) -> dict:
    return {"type": "sub", "title": title}


def text(*parts: str) -> dict:
    return {"type": "text", "text": "\n\n".join(p for p in parts if p)}


def tile(value: str, label: str, note: str = "", *, estimate: bool = False) -> dict:
    return {"value": value, "label": label, "note": note, "estimate": estimate}


def tiles(*items: dict) -> dict:
    return {"type": "tiles", "items": [i for i in items if i["value"]]}


def fact_rows(*rows: tuple[str, str]) -> dict:
    return {"type": "facts", "rows": [{"name": n, "text": t} for n, t in rows if t]}


def table(columns: list[str], rows: list[list], *, tabs: int | None = None) -> dict:
    return {"type": "table", "columns": columns, "rows": [[str(c) for c in r] for r in rows], "filter": tabs}


def chart(title: str, unit: str, labels: list[str], series: list[tuple[str, list[float]]], note: str = "") -> dict:
    return {"type": "chart", "title": title, "unit": unit, "labels": labels, "series": [{"name": n, "values": v} for n, v in series], "note": note}


def note(title: str, words: str, tone: str = "info") -> dict:
    return {"type": "note", "tone": tone, "title": title, "text": words}


def lists(*items: tuple[str, str, list[str]]) -> dict:
    return {"type": "lists", "items": [{"title": t, "tone": tone, "points": p} for t, tone, p in items if p]}


def bullets(points: list[str]) -> str:
    return "\n".join(f"- {p}" for p in points if p)


def numbered(points: list[str]) -> str:
    """Counted by code. A model now and then counts as well."""
    return "\n".join(f"{n}. {p}" for n, p in enumerate((re.sub(r"^\d+[.)]\s*", "", x) for x in points if x), 1))


def code(words: str, lang: str = "text") -> dict:
    return {"type": "code", "lang": lang, "text": words}


def plan(items: list[tuple[str, str, str]]) -> dict:
    return {"type": "plan", "items": [{"when": w, "title": t, "text": x} for w, t, x in items]}


def diagram(nodes: list[dict], edges: list[dict]) -> dict:
    """Only edges between nodes that are there, and each once."""
    ids, seen, kept = {n["id"] for n in nodes}, set(), []
    for e in edges:
        if e["from"] in ids and e["to"] in ids and e["from"] != e["to"] and (e["from"], e["to"]) not in seen:
            seen.add((e["from"], e["to"]))
            kept.append({"from": e["from"], "to": e["to"], "label": e.get("label", "")})
    return {"type": "diagram", "nodes": nodes, "edges": kept}


def used_sources(blocks: list[dict]) -> set[int]:
    """The numbers that the texts of the blocks cite."""
    def words(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for k, v in value.items():
                if k not in ("type", "id"):
                    yield from words(v)
        elif isinstance(value, list):
            for v in value:
                yield from words(v)
    return {int(n) for w in words(blocks) for group in re.findall(r"\[(\d+(?:\s*,\s*\d+)*)\]", w) for n in group.split(",")}


def estimates(blocks: list[dict]) -> int:
    """The numbers of ours on a page: marked tiles, bars of a chart of estimates, and targets of a table that says that they are assumed."""
    return (sum(i.get("estimate", False) for x in blocks if x["type"] == "tiles" for i in x["items"]) + sum(len(s["values"]) for x in blocks if x["type"] == "chart" for s in x["series"] if "estimate" in s["name"])
            + sum(len(x["rows"]) for x in blocks if x["type"] == "table" and any(re.search(r"\((?:assumed|target|est\.)\)", c) for c in x["columns"])))


# ── as Markdown ──────────────────────────────────────────────────────────────


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |"


def _table(columns: list[str], rows: list[list[str]]) -> str:
    return "\n".join([_row(columns), _row(["---"] * len(columns)), *(_row(r) for r in rows)])


def _block(b: dict) -> str:
    kind = b["type"]
    if kind == "section":
        return f"## {b['title']}"
    if kind == "sub":
        return f"### {b['title']}"
    if kind == "text":
        return b["text"]
    if kind == "tiles":
        return "\n".join(f"- **{i['value']}** {i['label']}{' (estimate)' if i.get('estimate') else ''}{'. ' + i['note'] if i.get('note') else ''}" for i in b["items"])
    if kind == "facts":
        return "\n\n".join(f"**{r['name']}:**{chr(10) + chr(10) if r['text'].startswith('- ') else ' '}{r['text']}" for r in b["rows"])
    if kind == "table":
        return _table(b["columns"], b["rows"])
    if kind == "chart":
        head = f"**{b['title']}** ({b['unit']})\n\n" if b.get("title") else ""
        return head + _table(["", *(s["name"] for s in b["series"])], [[label, *(f"{s['values'][i]:g}" for s in b["series"])] for i, label in enumerate(b["labels"])]) + (f"\n\n{b['note']}" if b.get("note") else "")
    if kind == "note":
        return f"> **{b['title']}** {b['text']}"
    if kind == "lists":
        return "\n\n".join(f"**{i['title']}**\n\n{bullets(i['points'])}" for i in b["items"])
    if kind == "diagram":
        names = {n["id"]: n["title"].replace('"', "'") for n in b["nodes"]}
        lines = [f'  {i}["{t}"]' for i, t in names.items()] + [f"  {e['from']} -->{'|' + e['label'].replace('|', '/') + '|' if e['label'] else ''} {e['to']}" for e in b["edges"]]
        return "```mermaid\nflowchart TD\n" + "\n".join(lines) + "\n```"
    if kind == "code":
        return f"```{b['lang']}\n{b['text']}\n```"
    if kind == "plan":
        return "\n".join(f"- **{i['when']}{': ' + i['title'] if i['title'] else ''}** {i['text']}" for i in b["items"])
    if kind == "screens":
        return "\n\n".join(f"### Screen {n}: {s['title']}\n\n{s['purpose']}\n\n" + "\n\n".join(x for p in s["parts"] if (x := _part(p))) for n, s in enumerate(b["screens"], 1))
    return ""


def _part(p: dict) -> str:
    if p["type"] == "form":
        return f"**{p['title']}**\n\n" + "\n".join(f"- {f['label']}: {f['value']}" for f in p["fields"])
    if p["type"] == "actions":
        return "Buttons: " + ", ".join(i["text"] for i in p["items"])
    return _block({"filter": None, **p})


def markdown(page: dict) -> str:
    parts = [f"# {page['title']}", page["summary"], *(_block(b) for b in page["blocks"])]
    if page["sources"]:
        parts += ["## Sources", "\n".join(f"{s['n']}. [{s['title'].replace('[', '(').replace(']', ')')}]({s['url']}), {s['site']}" for s in page["sources"])]
    if caveats := page["checks"].get("caveats"):
        parts += ["## What to know about this", bullets(caveats)]
    return "\n\n".join(p for p in parts if p).strip() + "\n"
