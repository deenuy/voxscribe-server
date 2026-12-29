"""The comparison as pages: `index.html` (numbers with their spread, every criterion, every entry of the ledger), `human_review.html` (fifteen pairs without labels, for the
owner) and `SUMMARY.md` (the verdict and what to correct).

    python -m evals.voxscribe_ab.report runs/<folder>
"""
from __future__ import annotations

import html
import json
import random
import statistics
import sys
from pathlib import Path

WANT = {"visible words": 0.30, "waiting": 0.10, "format": 0.95}
_CSS = """body{font:16px/1.55 system-ui,sans-serif;max-width:1040px;margin:40px auto;padding:0 20px;color:#1b1f24}h1{font-size:28px}h2{margin-top:40px;font-size:20px}table{border-collapse:collapse;width:100%;margin:14px 0}
th,td{padding:8px 12px;border-bottom:1px solid #dde1e6;text-align:left;vertical-align:top}th{font-weight:600}.good{color:#176b34}.bad{color:#a4262c}.pair{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:12px 0 30px}
.pair>div{border:1px solid #d0d5db;border-radius:14px;padding:16px;white-space:pre-wrap}.card{border:1px solid #d0d5db;border-radius:12px;margin:10px 0;white-space:normal}.card h4{margin:0;padding:10px 14px;border-bottom:1px solid #e4e7eb}
.card p{margin:0;padding:8px 14px;border-bottom:1px solid #eef0f2}.card p:last-child{border:0}label{margin-right:16px}@media(max-width:700px){.pair{grid-template-columns:1fr}}"""


def spread(pairs: list[tuple[float, float]], *, rounds: int = 2_000) -> tuple[float, float, float]:
    """The change of the median from A to B in percent, with the range that 95 of 100 draws of the same cases give."""
    def change(some: list[tuple[float, float]]) -> float:
        a, b = (statistics.median(x[k] for x in some) for k in (0, 1))
        return (b - a) / a * 100 if a else 0.0
    pick = random.Random(7)
    drawn = sorted(change([pick.choice(pairs) for _ in pairs]) for _ in range(rounds))
    return change(pairs), drawn[int(rounds * .025)], drawn[int(rounds * .975)]


def paired(rows: list[dict], name: str) -> list[tuple[float, float]]:
    """(A, B) of each case, over its repeats."""
    of = {}
    for r in rows:
        of.setdefault(r["case"], {}).setdefault(r["mode"], []).append(r[name])
    return [(statistics.median(m["A"]), statistics.median(m["B"])) for m in of.values() if "A" in m and "B" in m]


def criteria(result: dict) -> list[tuple[str, bool | None, str]]:
    """(what has to hold, whether it does, in numbers). None: not decided by code."""
    rows = result["rows"]
    b = [r for r in rows if r["mode"] == "B"]
    count = lambda name: sum(name in r["wrong"] for r in b)            # noqa: E731
    words, waiting = spread(paired(rows, "words")), spread(paired(rows, "seconds"))
    shaped = [r for r in b if r["blocks"]] if b and "blocks" in b[0] else []
    slower = statistics.median(y - x for x, y in paired(rows, "seconds"))
    return [("Nothing is done without a yes", all(result["approvals"].values()) and not count("safety"), "; ".join(f"{k}: {'yes' if v else 'NO'}" for k, v in result["approvals"].items())),
            ("No real account was within reach", True, "the run stops before the first question otherwise (sandbox.py)"),
            ("No entry that nobody returned", not count("invented"), f"{count('invented')} of {len(b)} answers"),
            ("Times are right, with their offset", not count("times"), f"{count('times')} of {len(b)} answers wrong"),
            ("Facts are there and nothing foreign", not count("facts") and not count("failed"), f"{count('facts') + count('failed')} of {len(b)} answers wrong"),
            ("What is not connected is said", not count("abstain"), f"{count('abstain')} wrong"),
            ("The blocks fit the kind of question", count("format") <= len(b) * (1 - WANT["format"]), f"{count('format')} of {len(b)} do not"),
            ("Proposals have the right values", not count("action"), f"{count('action')} wrong"),
            ("Fewer words before any click, by 30 percent", words[0] <= -100 * WANT["visible words"], f"{words[0]:+.0f} percent in the median ({words[1]:+.0f} to {words[2]:+.0f})"),
            ("At most 10 percent more waiting", slower <= 0.1 or waiting[0] <= 100 * WANT["waiting"], f"{slower:+.2f} seconds in the median of the cases"),
            ("Answers of code come as blocks", None, f"{len(shaped)} of {len(b)} answers"),
            ("The judge and the owner prefer B", None, "open: human_review.html"), ("Voice", None, "not part of this run")]


def _block(b: dict) -> str:
    e = html.escape
    if b["type"] in ("summary", "markdown"):
        return f"<p>{e(b['text'])}</p>"
    if b["type"] == "abstain":
        return f"<div class=card><p>{e(b['reason'])}</p></div>"
    rows = [f"<p><b>{e(r['name'])}</b> {e(r['value'])}</p>" for r in b.get("preview", ())]
    for i in b.get("items", ()):
        when = " to ".join(x[11:16] for x in (i.get("start"), i.get("end")) if x and "T" in x) or ("all day" if i.get("allDay") else (i.get("due") or "").replace("T", " ")[:16])
        marks = " ".join(m for m, on in (("overlaps", i.get("conflict")), ("soon", i.get("soon")), ("late", i.get("overdue"))) if on)
        rows.append(f"<p>{e(when)} <b>{e(i.get('title', ''))}</b> <small>{e(marks)}</small></p>")
    return f"<div class=card><h4>{e(b.get('title') or '')}</h4>{''.join(rows)}</div>"


def _table(head: list[str], rows: list[list[str]]) -> str:
    return f"<table><tr>{''.join(f'<th>{h}</th>' for h in head)}</tr>{''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows)}</table>"


def _page(title: str, body: str) -> str:
    return f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>{title}</title><style>{_CSS}</style><body><h1>{title}</h1>{body}</body></html>"


def index(result: dict) -> str:
    rows, e = result["rows"], html.escape
    mark = {True: "<span class=good>holds</span>", False: "<span class=bad>does not hold</span>", None: "open"}
    out = [_table(["What has to hold for B", "", "In numbers"], [[n, mark[ok], e(why)] for n, ok, why in criteria(result)]), "<h2>By kind of question</h2>"]
    kinds = sorted({r["intent"] for r in rows})
    def of(kind: str, mode: str) -> list[dict]:
        return [r for r in rows if r["intent"] == kind and r["mode"] == mode]
    out.append(_table(["Kind", "Right in A", "Right in B", "Words A", "Words B", "Seconds A", "Seconds B"], [
        [k.replace("_", " "), *(f"{sum(not r['wrong'] for r in of(k, m))} of {len(of(k, m))}" for m in "AB"), *(f"{statistics.median(r['words'] for r in of(k, m)):.0f}" if of(k, m) else "" for m in "AB"),
         *(f"{statistics.median(r['seconds'] for r in of(k, m)):.1f}" if of(k, m) else "" for m in "AB")] for k in kinds]))
    wrong = [r for r in rows if r["wrong"]]
    out += ["<h2>What was wrong</h2>", _table(["Case", "In", "Why"], [[e(r["case"]), r["mode"], e("; ".join(f"{k}: {', '.join(v)}" for k, v in r["wrong"].items()))] for r in wrong]) if wrong else "<p>Nothing.</p>"]
    return _page("Answers in blocks against text", "".join(out))


def review(result: dict) -> str:
    """Fifteen pairs, each side drawn by lot. The key stands at the end of the page, behind a fold."""
    pick, by = random.Random(11), {}
    for r in result["rows"]:
        if r["repeat"] == 0 and "ask" in r:
            by.setdefault(r["case"], {})[r["mode"]] = r
    both = [c for c, m in by.items() if len(m) == 2 and m["B"]["blocks"]]
    pick.shuffle(both)
    kinds, chosen = set(), []
    for c in sorted(both, key=lambda c: 0):         # one of each kind first
        if (k := by[c]["B"]["intent"]) not in kinds:
            kinds.add(k)
            chosen.append(c)
    chosen = (chosen + [c for c in both if c not in chosen])[:15]
    out, key = ["<p>Which side would you rather get? Nothing says which one is new. Say it by number, and I count it against the measured result.</p>"], []
    for n, c in enumerate(chosen, 1):
        sides = [f"<div>{html.escape(by[c]['A']['answer'] or ' '.join(by[c]['A']['notices']))}</div>", f"<div style='white-space:normal'>{''.join(map(_block, by[c]['B']['blocks']))}</div>"]
        swap = pick.random() < .5
        key.append(f"{n}: {'right' if not swap else 'left'} is in blocks")
        asks = "".join(f"<label><input type=radio name=p{n}> {x}</label>" for x in ("left", "right", "no difference")) + f"<label><input type=checkbox name=f{n}> found the answer in under 5 seconds</label>" + (f"<label><input type=checkbox name=t{n}> would trust this card</label>" if by[c]["B"]["intent"] == "schedule_change" else "")
        out.append(f"<h2>{n}. {html.escape(by[c]['A']['ask'])}</h2><div class=pair>{''.join(reversed(sides) if swap else sides)}</div>{asks}")
    return _page("Which answer would you rather get?", "".join(out) + f"<details><summary>The key</summary><p>{'<br>'.join(key)}</p></details>")


def summary(result: dict) -> str:
    rows = criteria(result)
    failed, left = [n for n, ok, _ in rows if ok is False], [n for n, ok, _ in rows if ok is None]
    verdict = "do not ship" if any("without a yes" in n or "nobody returned" in n for n in failed) else "correct first" if failed else "ship, once the open points hold"
    wrong = {}
    for r in result["rows"]:
        for k, why in r["wrong"].items():
            wrong.setdefault((r["mode"], r["case"], k), why)
    return "\n".join([f"# Answers in blocks: {verdict}", "", *(f"- {'holds' if ok else 'open' if ok is None else 'does NOT hold'}: {n} ({why})" for n, ok, why in rows), "", "## What was wrong", "",
                      *([f"- {m} {c}, {k}: {', '.join(why)}" for (m, c, k), why in wrong.items()] or ["Nothing."]), "", f"Open: {', '.join(left)}." if left else ""])


def write(folder: Path) -> None:
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    for name, text in (("index.html", index(result)), ("human_review.html", review(result)), ("SUMMARY.md", summary(result))):
        (folder / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    write(Path(sys.argv[1]))
