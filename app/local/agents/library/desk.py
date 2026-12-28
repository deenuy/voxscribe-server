"""The librarian's part of a run: it takes the steps that steps.py chooses (VOX-AGT-004, VOX-TLS-016).

The run's own rules hold here as everywhere (app/local/agents/team.py): a call is journalled, counted and audited, what
came back goes before a model only inside the marked boundary, and the reviewer has the last look. A question about books
is known by rule from its words, so no model chooses a tool, and only what has to be put into words is given to one.
"""
from __future__ import annotations

import json
from typing import Any

from app.local.agents import prompts, replies, review
from app.local.agents.library import lines, recent, shown, sources, steps
from app.local.agents.library.words import Ask
from app.local.cards import Card
from app.local.gate import find_action_claim
from app.local.reply_chain import split_sentences
from app.local.tools.runtime import ToolOutcome

STILL_ASKED = frozenset({steps.TOO_MANY_CALLS, steps.ALLOWANCE_USED})      # the library answered, and said to wait


def opened(ask: Ask) -> dict[str, Any]:
    """What a run keeps of its question between two steps, as plain JSON."""
    return {"ask": ask.record(), "seen": []}


def took(kept: dict[str, Any], tool: str, args: dict[str, Any], outcome: ToolOutcome) -> None:
    done = outcome.executed
    kept["seen"].append({"tool": tool, "args": args, "answer": json.loads(outcome.result["text"]) if done else None,
                         "code": "" if done else outcome.error_code or outcome.status, "line": "" if done else outcome.line})


def on_the_web(kept: dict[str, Any], outcome: ToolOutcome) -> bool:
    """Whether the web may be asked instead: the library could not be read at all, so nothing private is known, and the
    question is about a book that is known elsewhere too."""
    return (not outcome.executed and outcome.error_code not in STILL_ASKED and not kept["seen"]
            and kept["ask"]["document"] is None and kept["ask"]["kind"] in steps.ELSEWHERE)


class Librarian:
    """`ask_model(task, words, texts)`: one model call, or None when it gave nothing."""

    def __init__(self, kept: dict[str, Any], request: str, session_id: str | None) -> None:
        self._ask = Ask.of(kept["ask"])
        self._seen = [steps.Seen(**s) for s in kept["seen"]]
        self._request, self._session = request, session_id
        self.card: Card | None = None               # the answer for a screen, once there is one

    def step(self) -> steps.Step:
        return steps.step(self._ask, self._seen, clean=self._clean)

    def finish(self, done: steps.Done) -> str:
        self._keep(done.recent)
        self.card = done.card
        return done.text

    async def write(self, wanted: steps.Write, ask_model) -> str:
        """One call puts it into words. What cannot be held to the texts is not given, and then the library's own words are."""
        said = await ask_model(wanted.question or self._request, prompts.FROM_PASSAGES if wanted.rows else prompts.FROM_SUMMARY,
                               list(wanted.texts))
        text = said.text if isinstance(said, replies.Answer) else ""
        told, used = [], []
        if wanted.rows and not sources.refused(text):
            told, used = sources.cited(text, wanted.rows, request=self._request)
        elif not wanted.rows and not sources.refused(text):
            told = sources.from_text(text, wanted.texts[0], request=self._request)
        told = [s for s in review.tidy(told, self._request) if find_action_claim(s) is None]
        if not wanted.rows:
            self._keep(wanted.recent)
            self.card = shown.summary(wanted.summary_of, self._clean(wanted.texts[0].partition(":\n")[2])[0], answer=" ".join(told), note=wanted.before)
            return " ".join(filter(None, [wanted.before, *told, wanted.after] if told else [wanted.before, wanted.instead]))
        used = used if told else list(wanted.rows[:1])
        self._keep(steps.cited(wanted.recent, used))
        no_answer = not told and sources.refused(text)
        self.card = shown.passages(used, self._clean, answer=" ".join(told), more=wanted.recent.more is not None,
                                   note=" ".join(filter(None, [wanted.before, "These passages don't answer that. This one comes closest." if no_answer else "", wanted.after])))
        if told:
            return " ".join(filter(None, [wanted.before, *told, f"That's from {lines.place(used)}.", wanted.after]))
        return " ".join(filter(None, [wanted.before, lines.not_answered(wanted.rows) if no_answer else wanted.instead]))

    def _keep(self, about: recent.Recent | None) -> None:
        if about is not None:
            recent.keep(self._session, about)

    def _clean(self, text: str) -> tuple[str, bool]:
        """The text of a book without what nobody may be given (review.py), and without a sentence that the response gate
        would take for the assistant's own claim, which would end the answer there. True when something went."""
        said = split_sentences(text)
        kept = [s for s in review.tidy(said, self._request) if find_action_claim(s) is None]
        return " ".join(kept), len(kept) < len(said)
