"""The instructions given to the language model, one folder for each step and one file for each version.

A file holds exactly what the model reads. `{tools}` is a value filled in by the caller, and a literal brace is written
twice. Git keeps the history. A second file is for the time when two versions are compared, or when going back must be
one line.

Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py). v1 of each is as it was there. The
later ones of plan, reflect and suggest speak of more places than books, and answer in short lines. A change needs a better number (docs/ask.md).
"""
from __future__ import annotations

from functools import cache
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).parent

# The version in use.
CURRENT = {
    "plan": "v3",       # split the question and choose where to look, in short lines
    "reflect": "v4",    # is each part covered, yes or no
    "write": "v1",      # the answer, with citations. v2 asks for lists, tables and code, and was less reliable in Bookhound
    "verify": "v2",     # does each passage support its claim. v1 with the form of its answer
    "suggest": "v3",    # what to ask next
    "learn": "v1",      # what the person stated in a session of a project (app/local/projects/learning.py)
    "notice": "v1",     # what they stated about themselves outside projects (app/local/projects/noticing.py)
    "offer": "v2",      # what Vox can do for a goal, and where to start (offer.py)
    "web_plan": "v1",   # a request as web searches (web.py)
    "web_write": "v2",  # an answer from pages of the web: a short version and at most three points
    "roundup": "v1",    # what is new for a routine (app/local/ask/routines/)
    "draft": "v1",      # a text for the person to check (draft.py)
    "general": "v1",    # what is generally known, when nothing the person keeps answers (general.py)
    "note": "v1",       # what a conversation was about, when the person wants notes (app/local/notes/)
    "talk": "v5",       # an answer in conversation (talk.py). v3: Vox as the character of its card (companion/selfcard.py). v4: no fact of the world is given as known. v5: a view on a topic, and still no fact given as known; the conversation so far stands before their words
    "about_me": "v2",   # a question of the person about themselves (app/local/about_me.py). v2: with who Vox is
    "routine": "v1",    # what a routine looks for
    "routine_item": "v2",   # one page that a routine found: what it is, where, and whether it fits (app/local/ask/routines/research.py)
    "scout_item": "v2",     # the same for Career Scout, with points and a reason (app/local/ask/scout/judge.py). The first four lines are those of routine_item
    "scout_answer": "v1",   # a question about what Career Scout found (app/local/ask/scout/chat.py)
    "films": "v1",      # the titles a web search names as new this week, one line each (app/local/feeds/movies.py)
}


def _template(name: str) -> str:
    return (HERE / name / f"{CURRENT[name]}.md").read_text(encoding="utf-8").removesuffix("\n")


def get(name: str, **values: str) -> str:
    """The current text with its values filled in. A value is never read as a template, whatever it contains."""
    return _template(name).format(**values)


def label(name: str) -> str:
    """Version and fingerprint, such as `v1-3f2a9c1b`. The fingerprint shows when a file was edited without a new version."""
    return f"{CURRENT[name]}-{sha256(_template(name).encode()).hexdigest()[:8]}"


@cache
def fingerprint() -> str:
    """One digest for all of them together: which instructions an answer of this engine was given."""
    return sha256("".join(label(name) for name in sorted(CURRENT)).encode()).hexdigest()[:8]


for _name in CURRENT:  # a missing file stops the start, and is not discovered halfway through a question
    _template(_name)
