"""The spoken opener of a voice turn (VOX-PSN-008): one short line said while Vox works, in place of the thinking line. Pure.

It is the template of personal_style/warmth.py for a question ("lookup"), so the words are the same as in Ask. The lines of a call are
rendered when it starts (voice/thinking.py), and a line that is not ready is not said. The name is said in at most one line in a row:
after a line that named the person, the next one does not.
"""
from __future__ import annotations

from app.local.personal_style import warmth

KIND = "lookup"                 # voice says the openers of a question only


def clip_texts(name: str | None) -> tuple[str, ...]:
    """Every line the call may say: each rotation, with the name and without it, since the name follows a line that had none."""
    if name is None:
        return ()
    return tuple(dict.fromkeys(warmth.opener(KIND, turn, n) for turn in range(4) for n in (name, "")))


def line_for(turn: int, name: str, named_last: bool) -> tuple[str, bool]:
    """(the line to say for this turn, whether it names the person)."""
    use = "" if named_last else name
    return warmth.opener(KIND, turn, use), bool(use)
