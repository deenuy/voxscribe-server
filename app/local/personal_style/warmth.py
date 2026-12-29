"""The opener and the closer around an answer (VOX-PSN-006). Fixed templates, chosen by code: no model writes them, so no step
can claim what it does not know.

Each kind of request has four templates, all different from one another, so a template comes back only after three other turns.
`{who}` is ", <name>" or nothing. No template holds a digit, a time or an amount, and none says that something was saved or
done: a test holds both. A closer never has a name, so the name is said at most once in an answer.
"""
from __future__ import annotations

import re

NAME_CHARS = 40
_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ '.\-]){0,39}")

OPENERS = {
    "lookup": ("Sure{who}. Let me check that.", "Okay{who}. Let me look.", "Let me check that{who}.", "Sure. Let me look that up{who}."),
    "research": ("On it{who}. I'm looking this up.", "Good{who}. Let me search for that.", "Let me look that up on the web{who}.", "Okay{who}. Looking on the web now."),
    "goal": ("Good question{who}. Let me think how I can help.", "Let me think about that with you{who}.", "Okay{who}. Let me see what I can do.", "Good one{who}. Let me work out the options."),
    "draft": ("Sure{who}. Let me write a first version.", "Okay{who}. Writing a first version now.", "Let me draft that{who}.", "Good{who}. Let me put a first version together."),
    "routine": ("Good idea{who}. Let me work out what to look for.", "Okay{who}. Let me see what to watch for.", "Let me work out the searches{who}.", "Sure{who}. Let me plan how to watch for that."),
    "work": ("On it{who}. This one takes a while.", "Okay{who}. This is longer work, so let me set it up.", "Let me set that up{who}.", "Good{who}. Let me get the longer work ready."),
    "action": ("Sure{who}. Let me set that up.", "Okay{who}. Let me get that ready for you.", "Let me get that ready{who}.", "Sure. Let me prepare that{who}."),
    "talk": ("Got it{who}.", "I hear you{who}.", "Thanks for telling me{who}.", "Okay{who}, I hear you."),
}

CLOSERS = {
    "research": ("Want me to look on the web for that?", "Should I search the web for that?", "Want me to look that up on the web?", "Shall I look on the web for that?"),
    "routine": ("Want me to keep watching for that?", "Should I keep an eye on that for you?", "Want me to bring you what is new on that?", "Shall I keep watching for that?"),
    "calendar": ("Want me to add it to your calendar?", "Should I put that in your calendar?", "Want me to add that to your calendar?", "Shall I add it to your calendar?"),
}


def clean_name(name: str) -> str:
    """The name as it may be said: letters, spaces, apostrophes, hyphens and full stops, at most 40 characters. Else nothing."""
    name = " ".join((name or "").split())[:NAME_CHARS].strip()
    return name if _NAME.fullmatch(name) else ""


def opener(kind: str, turn: int, name: str = "") -> str:
    """What is said before the work of a question begins; empty for a kind with no templates."""
    lines = OPENERS.get(kind)
    if not lines:
        return ""
    name = clean_name(name)
    return lines[turn % len(lines)].format(who=f", {name}" if name else "")


def closer(kind: str, turn: int) -> str:
    """The offer that follows a checked answer. Only for a kind with a card or a waiting action behind it, which the caller checks."""
    lines = CLOSERS.get(kind)
    return lines[turn % len(lines)] if lines else ""


# Said after a spoken answer (turns/closer.py). A line of "web" is an offer, and a yes to it looks the question up. A line of "close" offers nothing.
SPOKEN = {
    "web": ("Want me to check that on the web?", "Should I look on the web for more?", "Shall I check the web on that?", "Want me to see what the web says?"),
    "close": ("Hope that helps{who}.", "There you go{who}.", "That's what I have{who}.", "That's the short of it{who}."),
}
# Said when a spoken answer is late. Each is true whatever comes next.
LATE = ("One moment{who}.", "Let me see{who}.", "Give me a second{who}.", "Let me think{who}.")


def _any(lines) -> str:
    return "(?:" + "|".join(re.escape(line).replace(re.escape("{who}"), rf"(?:, [^.?!]{{1,{NAME_CHARS}}})?") for line in lines) + ")"


_CLOSE = re.compile(rf"\s*{_any(line for lines in SPOKEN.values() for line in lines)}\s*$")
_LATE = re.compile(rf"^\s*{_any(LATE)}\s+(?=\S)")


def spoken(kind: str, turn: int, name: str = "") -> str:
    """The last sentence of a spoken answer, or with "late" the one before it."""
    lines, name = LATE if kind == "late" else SPOKEN[kind], clean_name(name)
    return lines[turn % len(lines)].format(who=f", {name}" if name else "")


def bare(text: str) -> str:
    """A spoken answer without the sentences of ours before and after it."""
    return _CLOSE.sub("", _LATE.sub("", text))
