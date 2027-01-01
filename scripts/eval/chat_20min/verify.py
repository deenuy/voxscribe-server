"""The gate of the 20-minute conversation in the desktop chat. Passes or fails a run from its evidence, and writes result.json beside it.

    python3 scripts/eval/chat_20min/verify.py <run folder>

Reads records.jsonl (each message and answer with its times, out of the engine's own records), breaks.jsonl and the judge's raw output. It reads
no scorecard, no report and no word of whoever ran the test. Exit code 0: pass, 1: fail.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common as c  # noqa: E402
import net  # noqa: E402

MODE, SOURCE = "chat", "records.jsonl"
MESSAGES = 60
LATE_MS = 15_000
CUT = 2                         # the plan sends a new message into the middle of an answer twice. More unanswered ones than that are breaks
NOT_CHECKED = ["a window that froze or closed (whoever runs the test logs it with runner.py break)", "an error that the app or a log shows", "whether the words came in pieces or all at once",
               "whether a message without an answer, of which two are allowed, was cut on purpose"]


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _began(r: dict) -> int | None:
    """When the person had something to read. Without a first sentence of its own the whole answer came at once."""
    value = r.get("first_ms") if r.get("first_ms") is not None else r.get("ms")
    return None if value is None else int(value)


def cut(rows: list[dict]) -> list[int]:
    """The messages without an answer, because the next one was sent before an answer was due. The engine marks one only when words were shown."""
    return [n for n, (r, after) in enumerate(zip(rows, rows[1:])) if not (r.get("answer") or "").strip()
            and (r.get("interrupted") or not r.get("finished") and (_at(after["at"]) - _at(r["at"])).total_seconds() * 1000 < LATE_MS)][:CUT]


def found(rows: list[dict]) -> list[dict]:
    """The breaks that the records show."""
    if not rows:
        return []
    zero, on_purpose = _at(rows[0]["at"]), cut(rows)
    out, said = [], []
    for n, r in enumerate(rows):
        at, first = (_at(r["at"]) - zero).total_seconds(), _began(r)
        if not (r.get("answer") or "").strip():
            if n not in on_purpose:
                out.append({"at_s": at, "what": "a message got no answer", "by": "verify"})
        elif first is not None and first > LATE_MS:
            out.append({"at_s": at, "what": f"the answer began after {first / 1000:.1f} s", "by": "verify"})
        said.append((at, r.get("answer") or ""))
    return out + c.loops(said)


def check(folder: Path) -> dict:
    source = folder / SOURCE
    rows = sorted((r for r in c.lines(source) if (r.get("question") or "").strip()), key=lambda r: r["at"])
    zero = _at(rows[0]["at"]) if rows else None
    ended = max((r.get("finished") or r["at"] for r in rows), key=_at, default=None)
    span = (_at(ended) - zero).total_seconds() if rows else 0.0
    first = [((_at(r["at"]) - zero).total_seconds(), _began(r)) for r in rows if _began(r) is not None]
    end = max((at for at, _ in first), default=0.0)
    return c.verdict(MODE, folder, source, reached_s=span, begun=rows[0]["at"] if rows else None, ended=ended, breaks=found(rows),
                     needs={"20:00 between the first message and the last answer": span >= c.LONG_S, f"{MESSAGES} messages or more": len(rows) >= MESSAGES},
                     measured={"messages": len(rows), "cut_by_the_next_message": len(cut(rows)), "span_s": round(span, 1), "first_words_ms_p50": c.percentile([ms for _, ms in first], 50), "first_words_ms_p95": c.percentile([ms for _, ms in first], 95),
                               "p95_first_5_min": c.percentile([ms for at, ms in first if at < 300], 95), "p95_last_5_min": c.percentile([ms for at, ms in first if at > end - 300], 95)},
                     not_checked=NOT_CHECKED, drops=net.drops(folder, zero),
                     waits=[(at, None if (b := _began(r)) is None or not (r.get("answer") or "").strip() else at + b / 1000) for r in rows for at in [(_at(r["at"]) - zero).total_seconds()]])


def _rows(folder: Path) -> list[dict]:
    return sorted((r for r in c.lines(folder / SOURCE) if (r.get("question") or "").strip()), key=lambda r: r["at"])


def exchanges(folder: Path) -> list[dict]:
    """The talk for the report: {at_s, sent, they, vox, ms}. `sent` is the time of day when the engine got the message."""
    rows = _rows(folder)
    return [{"at_s": (_at(r["at"]) - _at(rows[0]["at"])).total_seconds(), "sent": r["at"], "they": r["question"], "vox": r.get("answer") or "", "ms": _began(r)} for r in rows]


def taken(folder: Path) -> dict:
    """How turns were taken: a message in the middle of an answer is handled when it was answered itself."""
    rows = _rows(folder)
    cuts = sorted({*cut(rows), *(n for n, r in enumerate(rows[:-1]) if r.get("interrupted"))})
    return {"interruptions tried": len(cuts), "interruptions handled": sum(bool((rows[n + 1].get("answer") or "").strip()) for n in cuts)}


def evidence(folder: Path) -> str:
    """What the judge reads: the messages with their times, and the numbers. Nothing that anybody wrote about them."""
    rows, r = sorted(c.lines(folder / SOURCE), key=lambda x: x["at"]), check(folder)
    zero = _at(rows[0]["at"])
    told = [f"[{c.clock((_at(x['at']) - zero).total_seconds())}] PERSON: {x['question']}\n    VOX, first words after {x.get('first_ms')} ms, all after {x.get('ms')} ms{', stopped because the next message came' if x.get('interrupted') else ''}: {x.get('answer') or '(nothing)'}" for x in rows]
    numbers = {k: r[k] for k in ("reached", "measured")}        # not the breaks that others found: the judge looks for itself
    return f"## What Vox knows about the person\n{c.known(folder)}\n\n## Numbers\n{json.dumps(numbers, indent=1)}\n\n## The conversation\n" + "\n".join(told)


if __name__ == "__main__":
    got = c.write(Path(sys.argv[1]).resolve(), check(Path(sys.argv[1]).resolve()))
    print(json.dumps(got, indent=1, ensure_ascii=False))
    sys.exit(0 if got["result"] == "pass" else 1)
