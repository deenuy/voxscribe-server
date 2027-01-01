"""Which rule let something go out (egress_log.allowed_by_rule). A code for the book and nothing else: what may go is decided in ask/outward.py and
tools/network.py, before anybody comes here.

    note(rule)      who decided it for the turn or the question that runs now says by which rule
    of(kind)        what the book writes down

What nobody said is told by what the work is for (a routine they set up, a watch, a feed), or else by the kind of the call.
"""
from __future__ import annotations

from collections import OrderedDict

from app.local import cause

ASKED, YES, CHOSEN, NEEDS_A_SOURCE, GOES_ON, NEAR = "asked_for_a_search", "said_yes", "chose_the_web", "question_needs_a_source", "goes_on_with_a_search", "place_near_them"
_BY_CAUSE = {cause.ROUTINE: "their_routine", cause.WATCH: "their_watch", cause.NOTICE: "notices_to_the_phone_on", cause.FEED: "feeds_on", cause.RUN: "work_they_asked_for"}
_BY_KIND = {"web_search": "web_search_on", "page": "page_found_or_given", "job_board": "their_routine", "google_maps": "place_asked_for", "openstreetmap": "place_asked_for",
            "weather": "weather_asked_for", "films": "films_on", "news": "feeds_on", "phone": "notices_to_the_phone_on", "connector": "connector_added", "google_account": "google_connected",
            "video": "link_they_gave", "sign_in_keys": "sign_in", "model": "model_they_chose"}
MOST = 256                      # turns whose rule is known: a search comes seconds after the decision
_said: OrderedDict[str, str] = OrderedDict()


def note(rule: str) -> None:
    now = cause.current()
    if key := now.turn or now.ref:
        _said[key] = rule
        _said.move_to_end(key)
        while len(_said) > MOST:
            _said.popitem(last=False)


def of(kind: str) -> str:
    now = cause.current()
    return _said.get(now.turn or now.ref or "") or _BY_CAUSE.get(now.kind) or _BY_KIND.get(kind, kind)
