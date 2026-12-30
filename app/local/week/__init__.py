"""The week overview: how the coming days look, in a voice turn and in chat (week_overview).

Requirement VOX-ANS-008 ("The week at a glance"). Notes on the design: docs/week-overview.md.

ranges.py   which days a question is about, in the device's zone
overview.py the facts, computed in code from the calendar's entries (the tool's answer)
speech.py   the sentences for voice, filled from those facts only
travel.py   travel from home for the in-person entries, through places.travel, or none
route.py    the rule that takes the question, its follow-ups, and the tool's steps
"""
