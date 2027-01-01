"""Drafting tasks from a transcript.

The model is asked for a short list of things someone agreed or was asked to do, never for anything it was not told
(a made-up task is worse than none). Its answer is parsed defensively: a reply that is not usable is an error the
person can retry, not an empty list that looks like "nothing to do".

draft_and_store() is the one way tasks are drafted and kept, after a summary and from the Generate route: it
reports the tasks step to the pipeline (working, then ready or failed with a reason) and bounds the model's time."""

import asyncio
import os
import re
from datetime import date, timedelta
from itertools import zip_longest

from voxscribe.meeting.llm_json import complete_json

from . import pipeline
from .errors import EngineError, ProviderUnavailableError
from .store_tasks import TaskStore
from .usage.features import doing
from .usage.meter import LimitReached

MAX_TASKS = 5  # SMART ceiling: max 5 tasks regardless of transcript length (see _task_ceiling)
# Room for a model that reasons before it answers: that reasoning counts against the limit, and a reply cut off
# before the answer is empty. Not retried automatically: a retry would double a wait that is already long.
MAX_REPLY_TOKENS = 4096
MAX_TRANSCRIPT_CHARS = 30000            # of one request. A longer recording is read in parts, one after the other
# Wall-clock cap on drafting. The same model as the summary and a prompt of the same size, so the same cap by default.
TASKS_TIMEOUT_S = int(os.getenv("VOXSCRIBE_TASKS_TIMEOUT_S", os.getenv("VOXSCRIBE_SUMMARY_TIMEOUT_S", "120")))

# Word count → max task ceiling (never a target; return fewer if fewer real actions exist)
def _task_ceiling(word_count: int) -> int:
    if word_count < 500:
        return 1
    if word_count < 1500:
        return 2
    if word_count < 3000:
        return 3
    if word_count < 6000:
        return 4
    return 5

SYSTEM = """\
You are a task extraction assistant. Read the transcript and produce a short, high-quality to-do list.

Rules:
- Only use commitments, decisions, or clear next steps that appear in the transcript. Do not invent work.
- Every task must be SMART: Specific (verb-first title), Measurable (a done condition), Achievable, Relevant, Time-bound.
- Give an owner only when the transcript names who is responsible. Otherwise omit it.
- Give a dueDate (YYYY-MM-DD) only when a deadline is stated or clearly implied. Use the conversation date to resolve \
relative words like "Friday" or "next week". Otherwise omit it.
- The detail field must contain: "Done when: [measurable condition]. Why: [one line tied to a stated goal]."
- Merge near-duplicates. If an item is too vague, skip it rather than guessing.
- If there are no actionable items, return an empty list.
- Output ONLY valid JSON (no markdown): \
{"tasks": [{"title": "verb-first string ≤120 chars", "detail": "Done when: … Why: …", "owner": "name or null", "dueDate": "YYYY-MM-DD or null"}]}\
"""

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _real_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


_CUES = re.compile(r"\b(need to|needs to|should|must|have to|let's|will|going to|remember to|don't forget|action item|todo|follow up)\b", re.I)


# What a deadline sounds like. Without any of it a date of the model is its own idea.
_SAID_WHEN = re.compile(r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|january|february|march|april|june|july|august|september|october|november|december|(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?|"
                        r"to(?:day|night|morrow)|deadline|due|weekend|(?:this|next|end of|end of the|by the end of|in an?|in (?:\d+|two|three|four|five|six|ten)) (?:day|week|month|quarter|year)s?|\d{1,2}(?:st|nd|rd|th)|\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2})\b", re.I)
_MAY = re.compile(r"\bMay\b(?= \d)|(?<=\b(?:in|of|by) )May\b")
FURTHEST = timedelta(days=730)


def grounded(drafts: list[dict], lines: list[str], held_on: str | None) -> list[dict]:
    """An owner only when the name was said or stands before a line, and a date only when one was spoken of and it can be meant. The model is told so too;
    this makes sure. The task itself stays: a person can add what is missing, and cannot see that something was invented."""
    said = "\n".join(lines)
    names, spoken = set(re.findall(r"\w+", said.lower())), bool(_SAID_WHEN.search(said) or _MAY.search(said))
    held = date.fromisoformat(held_on[:10]) if held_on and _real_date(held_on[:10]) else None
    for d in drafts:
        if d["owner"] and not names & (set(re.findall(r"\w+", d["owner"].lower())) - {"the", "a", "an", "and", "of"}):
            d["owner"] = None
        if d["dueDate"] and (not spoken or held and not held <= date.fromisoformat(d["dueDate"]) <= held + FURTHEST):
            d["dueDate"] = None
    return drafts


def parts(lines: list[str]) -> list[list[str]]:
    """The recording in pieces of whole lines, each small enough for one request."""
    out, size = [[]], 0
    for line in lines:
        if out[-1] and size + len(line) > MAX_TRANSCRIPT_CHARS:
            out.append([])
            size = 0
        out[-1].append(line)
        size += len(line) + 1
    return out


def build_prompt(lines: list[str], project: dict | None, held_on: str | None = None) -> tuple[str, int]:
    """Returns (prompt_text, word_count) so callers can compute the ceiling."""
    transcript = "\n".join(lines)[:MAX_TRANSCRIPT_CHARS]
    word_count = len(transcript.split())
    ceiling = _task_ceiling(word_count)
    head = ""
    if project:
        head = f"This conversation belongs to the project \"{project['name']}\""
        head += f": {project['description']}.\n\n" if project.get("description") else ".\n\n"
    when = f"The conversation took place on {held_on}.\n\n" if held_on else ""
    limit_line = f"Return at most {ceiling} task(s) based on transcript length ({word_count} words).\n\n"
    return f"{head}{when}{limit_line}Transcript:\n{transcript}", word_count


def clean_drafts(raw, ceiling: int = MAX_TASKS) -> list[dict]:
    """Keep well-formed drafts only: a string title (trimmed, at most 300), an optional detail, no repeats."""
    out, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            continue
        title = re.sub(r"\s+", " ", item["title"]).strip().rstrip(".")
        key = title.lower()
        if not title or key in seen:
            continue
        detail = item.get("detail")
        detail = re.sub(r"\s+", " ", detail).strip()[:2000] if isinstance(detail, str) and detail.strip() else None
        owner = item.get("owner")
        owner = (
            re.sub(r"\s+", " ", owner).strip()[:120]
            if isinstance(owner, str) and owner.strip() and owner.strip().lower() not in ("null", "n/a", "none", "")
            else None
        )
        due = item.get("dueDate")
        due = due.strip() if isinstance(due, str) and _DATE.fullmatch(due.strip()) and _real_date(due.strip()) else None
        seen.add(key)
        out.append({"title": title[:300], "detail": detail, "owner": owner, "dueDate": due})
        if len(out) >= ceiling:
            break
    return out


def extractive_drafts(lines: list[str]) -> list[dict]:
    """The built-in test engine has no model: pick sentences that sound like commitments. Deterministic."""
    drafts = []
    for line in lines:
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            if _CUES.search(sentence) and 8 <= len(sentence) <= 200:
                drafts.append({"title": sentence.strip().rstrip(".!?"), "detail": None, "owner": None, "dueDate": None})
    word_count = len(" ".join(lines).split())
    return clean_drafts(drafts, ceiling=_task_ceiling(word_count))


async def draft_tasks(llm, *, lines: list[str], project: dict | None, fake: bool, held_on: str | None = None, labelled: list[str] | None = None) -> list[dict]:
    if fake:
        return extractive_drafts(lines)
    if llm is None:
        raise ProviderUnavailableError("the on-device AI is not available")
    said, drafts = labelled or lines, []
    for part in parts(said):
        prompt_text, word_count = build_prompt(part, project, held_on)
        try:
            with doing("tasks"):
                parsed, _raw = await asyncio.to_thread(complete_json, llm, SYSTEM, prompt_text, MAX_REPLY_TOKENS, 0)
        except LimitReached as exc:             # the person's own limit: nothing is broken, and it says so
            raise EngineError(exc.code_seen, str(exc), 429) from None
        except Exception:
            raise ProviderUnavailableError("the on-device AI could not be reached") from None
        if parsed is None or not isinstance(parsed.get("tasks"), list):
            raise EngineError("ai_unreadable", "the AI did not return a usable task list; try again", 502)
        drafts.append(clean_drafts(parsed["tasks"], ceiling=_task_ceiling(word_count)))
    # The first of each part before the second of any, so that the end of a long recording is not crowded out by its beginning.
    in_turn = [d for row in zip_longest(*drafts) for d in row if d]
    return grounded(clean_drafts(in_turn, ceiling=_task_ceiling(sum(len(line.split()) for line in said))), said, held_on)


def failure_reason(exc: BaseException) -> str:
    """The pipeline reason for a drafting failure: a code, never the exception's text."""
    if isinstance(exc, asyncio.TimeoutError):
        return pipeline.MODEL_TIMEOUT
    if isinstance(exc, ProviderUnavailableError) or getattr(exc, "code", None) == LimitReached.code_seen:
        return pipeline.MODEL_UNAVAILABLE
    if isinstance(exc, EngineError) and exc.code == "ai_unreadable":
        return pipeline.UNUSABLE_OUTPUT
    return pipeline.MODEL_ERROR


async def draft_and_store(pool, llm, meeting_id: str, *, lines: list[str], labelled: list[str] | None,
                          project: dict | None, fake: bool, held_on: str | None,
                          timeout: float | None = None) -> tuple[list, int]:
    """Draft tasks and add the new ones to the scribe. Returns (created, skipped).

    Reports the tasks step: working, then ready, or failed with failure_reason(); the error is raised again for the
    caller. A timeout (TASKS_TIMEOUT_S unless given) is asyncio.TimeoutError, reported as model_timeout."""
    run = pipeline.start_run(meeting_id, "tasks")
    await pipeline.report(pool, meeting_id, "tasks", pipeline.WORKING)
    try:
        drafts = await asyncio.wait_for(
            draft_tasks(llm, lines=lines, labelled=labelled, project=project, fake=fake, held_on=held_on),
            timeout=(TASKS_TIMEOUT_S * len(parts(labelled or lines)) if timeout is None else timeout) + getattr(llm, "patience_s", 0),
        )
        created, skipped = await TaskStore(pool).add_generated(meeting_id, drafts)
    except asyncio.CancelledError:
        raise                               # an erase or a shutdown: nothing more is written for this scribe
    except Exception as exc:
        await pipeline.report(pool, meeting_id, "tasks", pipeline.FAILED, failure_reason(exc))
        raise
    finally:
        pipeline.end_run(meeting_id, "tasks", run)
    await pipeline.report(pool, meeting_id, "tasks", pipeline.READY)
    return created, skipped
