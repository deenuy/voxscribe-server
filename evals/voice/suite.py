"""The voice suite: hold the conversations, judge every answer, add it up.

Each turn goes to POST /v1/voice/turns as a voice client sends it, and the time to the first sentence is
taken here, so it includes the way to the engine. What a turn can come to:

  lost         no sentence, the scripted "I didn't catch that", a refusal in place of an answer, the
               model saying that it did not catch a plain question, or no answer from the engine at all
  wrong_route  a rule took a question for the model, or the model a question for a rule
  not_right    it was answered, without what the answer has to contain
  right
"""
from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import httpx

from app.local.voice.clause_splitter import split_into_clauses

DATA = Path(__file__).parent / "conversations.json"
THRESHOLDS = Path(__file__).parent.parent / "thresholds.json"
TURN_TIMEOUT_S = 60.0

LOST, WRONG_ROUTE, NOT_RIGHT, RIGHT = "lost", "wrong_route", "not_right", "right"

# Routes that say nothing when all is well, and what only the reply model can answer.
SILENT = ("control.", "stop")
MODEL = "llm"

# A question that was heard whole, answered as if it had not been.
_NOT_CAUGHT = re.compile(r"(?:didn['’]t|did not) (?:quite |really )?(?:catch|hear|get) (?:that|you|it|what)"
                         r"|(?:say|repeat) (?:that|it) again|could you repeat", re.IGNORECASE)
# The engine gives a reminder that nobody heard yet to the next conversation, which may be this one.
_OWED = re.compile(r"^(?:Earlier|While I was off), (?:you had a reminder|your .{1,60} timer ended)\b")


@dataclass(frozen=True)
class Heard:
    """What came back for one turn."""

    route: str = ""
    sentences: tuple[dict, ...] = ()
    session: str | None = None
    first_ms: int | None = None
    error: str | None = None        # a code: the engine did not answer the turn
    turn: str | None = None


@dataclass(frozen=True)
class Judged:
    conversation: str
    turn: int                       # 1, 2, 3 ... in its conversation
    say: str
    expected_route: str
    route: str
    outcome: str
    why: str = ""
    first_ms: int | None = None
    owed: int = 0
    answer: str = field(default="", repr=False)


def conversations(path: Path = DATA) -> list[dict]:
    data = json.loads(path.read_text())
    if data.get("synthetic") is not True:
        raise ValueError(f"{path.name}: a dataset says that it is synthetic")
    return data["conversations"]


def judge(conversation: str, n: int, turn: dict, heard: Heard) -> Judged:
    own = [s for s in heard.sentences if not _OWED.match(s["text"])]
    text = " ".join(s["text"] for s in own)

    def judged(outcome: str, why: str = "") -> Judged:
        return Judged(conversation, n, turn["say"], turn["route"], heard.route, outcome, why, heard.first_ms,
                      len(heard.sentences) - len(own), text)

    if heard.error is not None:
        return judged(LOST, heard.error)
    if not own and not turn["route"].startswith(SILENT):
        return judged(LOST, "nothing_said")
    replaced = [s["category"] for s in own if s["decision"] != "pass"]
    if replaced:
        return judged(LOST, replaced[0])
    if _NOT_CAUGHT.search(text) and turn["route"] != "repeat":
        return judged(LOST, "said_not_caught")
    if heard.route != turn["route"]:
        return judged(WRONG_ROUTE)
    if "says" in turn and not re.search(turn["says"], text, re.IGNORECASE):
        return judged(NOT_RIGHT, "expected_words_missing")
    if "never" in turn and re.search(turn["never"], text, re.IGNORECASE):
        return judged(NOT_RIGHT, "words_that_must_not_be_said")
    return judged(RIGHT)


def plain(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def told() -> set[str]:
    """What the conversations ask to have remembered, so that a run removes that and nothing else."""
    return {plain(re.sub(r"^remember that ", "", turn["say"], flags=re.IGNORECASE))
            for c in conversations() for turn in c["turns"] if turn["route"] == "remember"}


async def ask(http: httpx.AsyncClient, text: str, session: str | None) -> Heard:
    """One turn, streamed as a voice client reads it."""
    body, sentences, done, first, event = {"text": text, **({"sessionId": session} if session else {})}, [], {}, None, ""
    started = time.monotonic()
    try:
        async with http.stream("POST", "/v1/voice/turns", json=body, headers={"Accept": "text/event-stream"},
                               timeout=TURN_TIMEOUT_S) as res:
            if res.status_code != 200:
                return Heard(session=session, error=f"http_{res.status_code}")
            async for line in res.aiter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event == "sentence":
                    first = first if first is not None else int((time.monotonic() - started) * 1000)
                    sentences.append(json.loads(line[5:]))
                elif line.startswith("data:") and event == "done":
                    done = json.loads(line[5:])
    except httpx.TimeoutException:
        return Heard(session=session, error="timed_out")
    except (httpx.HTTPError, ValueError):
        return Heard(session=session, error="connection_lost")
    if not done:
        return Heard(session=session, sentences=tuple(sentences), error="not_finished")
    return Heard(done["route"], tuple(sentences), done["sessionId"], first, turn=done["turnId"])


async def spoken_over(http: httpx.AsyncClient, heard: Heard, clauses: int) -> str | None:
    """Tell the engine that the person heard only the first `clauses` of this reply, as the voice client does, and read what the
    conversation holds then. None when that is what was heard, else a code."""
    whole = [c for s in heard.sentences for c in split_into_clauses(s["text"])]
    told = await http.post(f"/v1/voice/turns/{heard.turn}/heard", json={"clauses": clauses, "cut": True}, timeout=15)
    if told.status_code != 200 or not told.json()["counted"]:
        return "report_not_counted"
    kept = (await http.get(f"/v1/meetings/{heard.session}/turns", timeout=15)).json()["items"]
    return None if kept and kept[-1]["reply"] == " ".join(whole[:clauses]) else "kept_what_was_not_heard"


async def hold(http: httpx.AsyncClient, conversation: dict, forget: Callable[[str], Awaitable[None]]) -> list[Judged]:
    """One conversation from its first turn to its last. The meetings it made are removed again, at once:
    a session that ends is summarized by the large model, which would slow the next conversation. A turn
    marked `new` comes after a goodbye, in a conversation of its own. After a turn with `cut` the person speaks over the
    reply when that many of its clauses were heard."""
    out, session, made = [], None, []
    for n, turn in enumerate(conversation["turns"], 1):
        if turn.get("new") and session:
            await ask(http, "Goodbye.", session)
            await forget(session)
            session = None
        heard = await ask(http, turn["say"], session)
        verdict = judge(conversation["id"], n, turn, heard)
        if "cut" in turn and verdict.outcome == RIGHT and (wrong := await spoken_over(http, heard, turn["cut"])):
            verdict = replace(verdict, outcome=NOT_RIGHT, why=wrong)
        out.append(verdict)
        session = heard.session
        if session and session not in made:
            made.append(session)
    for meeting in made:
        await forget(meeting)
    return out


# ── adding it up ─────────────────────────────────────────────────────────────


def percentile(values: list[int], share: int) -> int | None:
    """Nearest rank: a time that was measured, never one between two."""
    return sorted(values)[max(0, math.ceil(len(values) * share / 100) - 1)] if values else None


def _times(judged: list[Judged]) -> dict:
    ms = [j.first_ms for j in judged if j.first_ms is not None and j.outcome != LOST]
    return {"turns": len(ms), "p50_ms": percentile(ms, 50), "p95_ms": percentile(ms, 95), "p99_ms": percentile(ms, 99)}


def scores(judged: list[Judged]) -> dict:
    total, count = len(judged), {o: sum(j.outcome == o for j in judged) for o in (RIGHT, NOT_RIGHT, WRONG_ROUTE, LOST)}
    share = (lambda n: round(100 * n / total, 1)) if total else (lambda n: 0.0)
    return {"turns": total, "answered": total - count[LOST], "answered_percent": share(total - count[LOST]),
            "right": count[RIGHT], "right_percent": share(count[RIGHT]), "not_right": count[NOT_RIGHT],
            "wrong_routes": count[WRONG_ROUTE], "fallbacks": count[LOST],
            "first_sentence": {"model": _times([j for j in judged if j.route == MODEL]),
                               "rule": _times([j for j in judged if j.route and j.route != MODEL])}}


def missed(found: dict, limits: dict, *, times_count: bool) -> list[str]:
    """Every threshold that was missed, in words. The times count only when they were taken on the engine's own
    machine (VOX-OBS-009 item 4)."""
    out = []
    if found["turns"] < limits["turns_at_least"]:
        out.append(f"{found['turns']} turns were held, at least {limits['turns_at_least']} are needed")
    for name, words in (("answered_percent", "answered"), ("right_percent", "answered right")):
        if found[name] < limits[f"{name}_at_least"]:
            out.append(f"{found[name]} percent {words}, at least {limits[f'{name}_at_least']} is needed")
    for name, words in (("fallbacks", "answers lost"), ("wrong_routes", "wrong routes")):
        if found[name] > limits[f"{name}_at_most"]:
            out.append(f"{found[name]} {words}, at most {limits[f'{name}_at_most']} allowed")
    for route, limit in limits["first_sentence_p95_ms_at_most"].items():
        p95 = found["first_sentence"][route]["p95_ms"]
        if times_count and p95 is not None and p95 > limit:
            out.append(f"first sentence by a {route}: {p95} ms at the 95th percentile, at most {limit} allowed")
    return out


def as_record(found: dict, short: list[str], judged: list[Judged], about: dict) -> dict:
    return {**about, "scores": found, "missed": short, "passed": not short,
            "turns": [{k: v for k, v in asdict(j).items() if k != "answer"} for j in judged]}
