"""The first clause of an answer, said while the rest of its sentence is still being written (VOX-RPL-001, proposed).

The gate judges whole sentences, so the voice waits for the end of the first one, and a local model likes long ones. Letting
clauses out one by one would be weaker: "I have gone ahead, as you asked, and set your reminder" has no clause that a
rule finds fault with. This lets out at most the first clause, and only when that takes nothing from the gate:

    the clause passes the gate by itself, like any candidate, and is on record
    no claim of an action can begin in it      a rule that looks past a comma starts at "I" (app/local/gate.py), and what
                                               has no first person cannot be the start of what a rule finds later
    the policy has no pattern of its own       a pack's patterns cannot be told apart like that: personal product only
    the question is not about what changes     an answer that turns into a search is never begun
    it is the answer's own beginning           no reaction, no stock phrase, no bracket, which the register would take out

When the sentence is whole the gate judges all of it, the clause included, before another word of it is said. So nothing
that a rule finds fault with is said, in whole or in part. What can be heard that was not heard before is a harmless
beginning in front of the scripted line.

The voice makes its sound clause by clause anyway (clause_splitter.py), so nothing about how it sounds changes.
"""
from __future__ import annotations

import re

from app.local.voice import expression
from app.local.voice.clause_splitter import MIN_CLAUSE_WORDS

_BOUNDARY = re.compile(r"[,;:]\s+")
_FIRST_PERSON = re.compile(r"\b(?:i|me|my|mine|we|us|our|let's)\b", re.IGNORECASE)      # "I've" and "I'll" have an "I" too
_ODD = re.compile(r"[\[\](){}*_<>\"“”|\n]")


def allowed(policy, text: str) -> bool:
    """Whether an answer to `text` may begin early under this policy (gate_policy.LoadedPolicy)."""
    from app.local.voice.delegate_lane import needs_lookup

    pack = policy.engine.pack
    return policy.stamp.mode == "personal" and pack.posture == "denylist" and not pack.deny_patterns and not needs_lookup(text)


def first_clause(so_far: str) -> str | None:
    """The clause that may be said of a first sentence that is not whole yet, or None."""
    text = so_far.lstrip()
    for m in _BOUNDARY.finditer(text):
        if len(text[:m.start()].split()) >= MIN_CLAUSE_WORDS:       # the same place where the voice cuts it
            clause = text[:m.start() + 1]
            break
    else:
        return None
    if _FIRST_PERSON.search(clause.replace("’", "'")) or _ODD.search(clause):
        return None
    return clause if expression.keeps_opening(clause) else None


def rest_of(whole: str, clause: str) -> str | None:
    """What is left to say of the sentence once `clause` was said. None: it is another sentence."""
    said, all_ = clause.rstrip(",;:"), whole.strip()
    return all_[len(said):].lstrip(" ,;:") if all_.startswith(said) else None
