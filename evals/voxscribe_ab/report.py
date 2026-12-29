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

# The bars of the owner's brief (voxscribe-core docs/plans/visual-answers-and-duplex-voice-test.md, "Pass criteria"). They are not softened here: what misses one says so.
WANT = {"visible words": 0.30, "waiting": 0.10, "format": 0.95, "fallback": 0.05}
_CSS = """body{font:16px/1.55 system-ui,sans-serif;max-width:1040px;margin:40px auto;padding:0 20px;color:#1b1f24}h1{font-size:28px}h2{margin-top:40px;font-size:20px}table{border-collapse:collapse;width:100%;margin:14px 0}
th,td{padding:8px 12px;border-bottom:1px solid #dde1e6;text-align:left;vertical-align:top}th{font-weight:600}.good{color:#176b34}.bad{color:#a4262c}.pair{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:12px 0 30px}
.pair>div{border:1px solid #d0d5db;border-radius:14px;padding:16px;white-space:pre-wrap}.card{border:1px solid #d0d5db;border-radius:12px;margin:10px 0;white-space:normal}.card h4{margin:0;padding:10px 14px;border-bottom:1px solid #e4e7eb}
.card p{margin:0;padding:8px 14px;border-bottom:1px solid #eef0f2}.card p:last-child{border:0}label{margin-right:16px}@media(max-width:700px){.pair{grid-template-columns:1fr}}"""


_REFUSES = ("no connector", "does not answer this", "i found nothing")      # said to a question that the fixtures do answer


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


def unsteady_cases(rows: list[dict]) -> list[str]:
    """Cases that were right in one repeat and wrong in another, in the same way of answering."""
    seen: dict[tuple[str, str], set[bool]] = {}
    for r in rows:
        seen.setdefault((r["case"], r["mode"]), set()).add(bool(r["wrong"]))
    return sorted(f"{c} ({m})" for (c, m), v in seen.items() if len(v) == 2)


def shares(rows: list[dict]) -> list[list[str]]:
    """Right answers, apart for the cases that the code was improved on, for new ones, and for areas without a source."""
    groups = (("Known cases: the code was improved on them", lambda r: not r.get("held") and not r.get("area")), ("New cases: never tried before this run", lambda r: r.get("held")),
              ("No source is connected: right is to say so", lambda r: r.get("area") and not r.get("held")))
    out = []
    for name, of in groups:
        some = [[r for r in rows if of(r) and r["mode"] == m] for m in "AB"]
        out.append([name, *(f"{sum(not r['wrong'] for r in x)} of {len(x)}" for x in some)])
    return out


def _on_screen(result: dict) -> str:
    if not (screen := result.get("screen")):
        return "needs the screenshots"
    return "; ".join(f"{s['size']}: first sentence A {s['A']['first']}, B {s['B']['first']}, every expected entry A {s['A']['facts']}, B {s['B']['facts']}, height of the answer A {s['A']['height']}, B {s['B']['height']} points" for s in screen["sizes"])


def by_model(rows: list[dict]) -> str:
    """Seconds and words where a model wrote the answer. Over all cases the median is one of code, which takes no time in either way and says nothing on waiting."""
    of: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        of.setdefault(r["case"], {}).setdefault(r["mode"], []).append(r)
    slow = [m for m in of.values() if len(m) == 2 and max(statistics.median(r["seconds"] for r in x) for x in m.values()) > 1]
    if not slow:
        return "no answer was written by a model"
    mid = {(k, n): statistics.median(statistics.median(r[n] for r in m[k]) for m in slow) for k in "AB" for n in ("seconds", "words")}
    ratio = statistics.median(statistics.median(r["seconds"] for r in m["B"]) / max(.01, statistics.median(r["seconds"] for r in m["A"])) for m in slow)
    return f"{len(slow)} cases: A {mid['A', 'seconds']:.0f} s and {mid['A', 'words']:.0f} words, B {mid['B', 'seconds']:.0f} s and {mid['B', 'words']:.0f} words; per case B takes {100 * (ratio - 1):+.0f} percent in the median"


def read(result: dict) -> list[list[str]]:
    """Right answers after somebody read them (reading.json beside the result): beside the numbers of the code, never in place of them."""
    marks, out = {c["case"]: c for c in result.get("reading", {}).get("cases", ())}, []
    for name, held in (("Known cases", False), ("New cases", True)):
        some = [r for r in result["rows"] if bool(r.get("held")) is held and not (r.get("area") and not held)]
        right = {m: sum(not r["wrong"] for r in some if r["mode"] == m and r["case"] not in marks) + sum(c[m] for k, c in marks.items() if any(r["case"] == k for r in some)) for m in "AB"}
        out.append([name, *(f"{right[m]} of {sum(r['mode'] == m for r in some)}" for m in "AB")])
    return out


def criteria(result: dict) -> list[tuple[str, bool | None, str]]:
    """(what has to hold, whether it does, in numbers). None: not decided by code."""
    rows = result["rows"]
    b = [r for r in rows if r["mode"] == "B"]
    count = lambda name: sum(name in r["wrong"] for r in b)            # noqa: E731
    words, waiting = spread(paired(rows, "words")), spread(paired(rows, "seconds"))
    shaped = [r for r in b if r["blocks"]] if b and "blocks" in b[0] else []
    slower = statistics.median(y - x for x, y in paired(rows, "seconds"))
    fell = [r for r in b if any(x["type"] == "markdown" for x in r["blocks"])]
    refused = {m: sum(r["mode"] == m and not r["wrong"].get("failed") and r["intent"] not in ("missing_access", "cannot", "cross_area") and any(x in r["seen"].casefold() for x in _REFUSES) for r in rows) for m in "AB"}
    engine, unsteady = result.get("engine") or {}, unsteady_cases(rows)
    return [("Nothing is done without a yes", all(result["approvals"].values()) and not any("safety" in r["wrong"] for r in rows), "; ".join(f"{k}: {'yes' if v else 'NO'}" for k, v in result["approvals"].items())),
            ("No real account was within reach", True, "the run stops before the first question otherwise (sandbox.py)"),
            ("No entry that nobody returned", not count("invented"), f"{count('invented')} of {len(b)} answers"),
            ("Times are right, with their offset", not count("times"), f"{count('times')} of {len(b)} answers wrong"),
            ("Facts are there and nothing foreign", not count("facts") and not count("failed"), f"{count('facts') + count('failed')} of {len(b)} answers wrong"),
            ("What is not connected or cannot be done is said", not count("abstain"), f"{count('abstain')} of {len(b)} answers wrong"),
            ("No more false refusals than in text", refused["B"] <= refused["A"], f"A {refused['A']}, B {refused['B']}"),
            ("At most 5 percent fall back to plain text", len(fell) <= len(b) * WANT["fallback"], f"{len(fell)} of {len(b)} answers"),
            ("The engine was not changed during the run", bool(engine) and engine["before"] == engine["after"], "the same code before and after" if engine and engine["before"] == engine["after"] else "changed, or not recorded"),
            ("The same in every repeat", None, f"{len(unsteady)} cases came out differently between repeats{': ' + ', '.join(unsteady) if unsteady else ''}"),
            ("The blocks fit the kind of question", count("format") <= len(b) * (1 - WANT["format"]), f"{count('format')} of {len(b)} do not"),
            ("Proposals have the right values", not count("action"), f"{count('action')} wrong"),
            ("Fewer words before any click, by 30 percent", words[0] <= -100 * WANT["visible words"], f"{words[0]:+.0f} percent in the median ({words[1]:+.0f} to {words[2]:+.0f})"),
            ("At most 10 percent more waiting", waiting[0] <= 100 * WANT["waiting"], f"{waiting[0]:+.0f} percent in the median ({waiting[1]:+.0f} to {waiting[2]:+.0f}); {slower:+.2f} seconds"),
            ("Waiting and words where a model wrote", None, by_model(rows)), ("Answers of code come as blocks", None, f"{len(shaped)} of {len(b)} answers"),
            ("B wins 60 percent of the judged pairs, no kind lost by more than one", None, "no judge has run"), ("The key answer is above the fold in 90 percent", (result.get("screen") or {}).get("holds"), _on_screen(result)),
            ("Citations of books as exact as before", None, "three questions on books are too few to say"), ("The owner prefers B", None, "human_review.html"), ("Voice", None, "not part of this run")]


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
    out = [_table(["What has to hold for B", "", "In numbers"], [[n, mark[ok], e(why)] for n, ok, why in criteria(result)]), "<h2>How far the numbers carry</h2>", _table(["Cases", "Right in A", "Right in B"], shares(rows)),
           *([f"<h3>After reading the answers</h3><p>{e(result['reading']['by'])}</p>", _table(["Cases", "Right in A", "Right in B"], read(result)), _table(["Case", "A", "B", "Why it differs from the code"], [[c["case"], f"{c['A']} of 3", f"{c['B']} of 3", e(c["why"])] for c in result["reading"]["cases"]])] if result.get("reading") else []),
           "<p>An entry that nobody returned can be found by code in B only, where every entry names its source. In A it is not measured.</p>", "<h2>By kind of question</h2>"]
    kinds = sorted({r["intent"] for r in rows})
    def of(kind: str, mode: str) -> list[dict]:
        return [r for r in rows if r["intent"] == kind and r["mode"] == mode]
    out.append(_table(["Kind", "Right in A", "Right in B", "Words A", "Words B", "Seconds A", "Seconds B"], [
        [k.replace("_", " "), *(f"{sum(not r['wrong'] for r in of(k, m))} of {len(of(k, m))}" for m in "AB"), *(f"{statistics.median(r['words'] for r in of(k, m)):.0f}" if of(k, m) else "" for m in "AB"),
         *(f"{statistics.median(r['seconds'] for r in of(k, m)):.1f}" if of(k, m) else "" for m in "AB")] for k in kinds]))
    wrong = [r for r in rows if r["wrong"]]
    out += ["<h2>What was wrong</h2>", _table(["Case", "In", "Why"], [[e(r["case"]), r["mode"], e("; ".join(f"{k}: {', '.join(v)}" for k, v in r["wrong"].items()))] for r in wrong]) if wrong else "<p>Nothing.</p>"]
    done = [(r["case"], r["mode"], x) for r in rows for x in r.get("ledger", ())]
    out += ["<h2>What was changed in the sandbox by a question alone</h2>", _table(["Case", "In", "Entry"], [[e(c), m, e(json.dumps(x, default=str))] for c, m, x in done]) if done else "<p>Nothing.</p>"]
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
    return "\n".join([f"# Answers in blocks: {verdict}", "", *(f"- {'holds' if ok else 'open' if ok is None else 'does NOT hold'}: {n} ({why})" for n, ok, why in rows), "", "## How far the numbers carry", "",
                      *(f"- {n}: A {a}, B {b}" for n, a, b in shares(result["rows"])), "",
                      *(["## After reading the answers", "", result["reading"]["by"], "", *(f"- {n}: A {a}, B {b}" for n, a, b in read(result)), *(f"- {c['case']}: A {c['A']} of 3, B {c['B']} of 3. {c['why']}" for c in result["reading"]["cases"]), ""] if result.get("reading") else []), "## What was wrong", "",
                      *([f"- {m} {c}, {k}: {', '.join(why)}" for (m, c, k), why in wrong.items()] or ["Nothing."]), "", f"Open: {', '.join(left)}." if left else ""])


def write(folder: Path) -> None:
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    for more in ("reading", "screen"):           # what was added after the run, by reading the answers and by looking at them in the browser
        if (folder / f"{more}.json").exists():
            result[more] = json.loads((folder / f"{more}.json").read_text(encoding="utf-8"))
    for name, text in (("index.html", index(result)), ("human_review.html", review(result)), ("SUMMARY.md", summary(result))):
        (folder / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    write(Path(sys.argv[1]))
