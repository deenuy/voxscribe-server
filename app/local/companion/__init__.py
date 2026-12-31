"""How Vox answers as a companion, one way for the chat, the small chat and the voice (VOX-PSN-010).

    profile.py    AboutMe, what Vox knows about the person, and which of their questions is about themselves
    state.py      the session, shared by writing and speaking: what was said, asked and joked. In memory, for two hours
    selfcard.py   SelfCard, what Vox knows about itself: its name, its looks, who built it, where it lives
    planner.py    what kind of moment this is, and what suits it. By rule, with no model
    examples.py   a pool of examples for each kind of moment, from which three are shown to the model
    guard.py      plain code after the model: questions, teasing, repeats, figures, and whether a reply stays in character

Nothing here reads a database or asks a model, and it imports no other part of the engine: app/local/about_me.py brings the profile and
the wording together. Facts come first: this shapes how something is said, and never what. It does not touch refusals, read-backs or the
words for danger, and no word of the person goes to a log.
"""
from app.local.companion.guard import borrowed, broke, copied, denies, passed, stream, tidy, wrong
from app.local.companion.planner import (
    DISTRESS,
    GOOD,
    PLAIN,
    PLAY,
    SELF,
    STRESS,
    TOPIC,
    WRONG,
    Plan,
    is_told,
    is_topic,
    plan,
    situation_of,
)
from app.local.companion.selfcard import SelfCard
from app.local.companion.state import (
    Trial,
    clear,
    counted,
    offer,
    offered,
    on,
    state,
    trial,
    withdrawn,
)
from app.local.companion.state import sentences as state_sentences

__all__ = ["DISTRESS", "GOOD", "PLAIN", "PLAY", "Plan", "SELF", "STRESS", "SelfCard", "TOPIC", "Trial", "WRONG", "borrowed", "broke", "clear", "copied", "counted", "denies", "is_told", "is_topic", "offer", "offered", "on", "passed", "plan", "situation_of", "state",
           "state_sentences", "stream", "tidy", "trial", "withdrawn", "wrong"]
