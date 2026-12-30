"""How Vox answers as a companion, one way for the chat, the small chat and the voice (VOX-PSN-010).

    profile.py    AboutMe, what Vox knows about the person, and which of their questions is about themselves
    state.py      the session, shared by writing and speaking: what was said, asked and joked. In memory, for two hours
    planner.py    what kind of moment this is, and what suits it. By rule, with no model
    examples.py   a pool of examples for each kind of moment, from which three are shown to the model
    guard.py      plain code after the model: the line for "who am I?", questions, teasing, repeats, figures

Nothing here reads a database or asks a model, and it imports no other part of the engine: app/local/about_me.py brings the profile and
the wording together. Facts come first: this shapes how something is said, and never what. It does not touch refusals, read-backs or the
words for danger, and no word of the person goes to a log.
"""
from app.local.companion.guard import borrowed, copied, passed, stream, tidy
from app.local.companion.planner import (
    DISTRESS,
    GOOD,
    PLAIN,
    STRESS,
    WRONG,
    Plan,
    is_told,
    plan,
    situation_of,
)
from app.local.companion.state import clear, on, state
from app.local.companion.state import sentences as state_sentences

__all__ = ["DISTRESS", "GOOD", "PLAIN", "Plan", "STRESS", "WRONG", "borrowed", "clear", "copied", "is_told", "on", "passed", "plan", "situation_of", "state", "state_sentences", "stream", "tidy"]
