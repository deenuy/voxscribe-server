"""Which words ask Vox about its own work (VOX-WCH-007, VOX-RSP-006). Pure rules on the whole sentence.

A reply model answered "what are you watching for me?" with work that nobody was doing. So these are never its to answer:
they are matched here, before any model is asked, and answered from rows (report.py). A sentence that only contains such
words ("what are you doing in the garden scene?") matches nothing.
"""
from __future__ import annotations

import re

WATCHING, DOING, DONE, LEFT_OUT, WHY = "watching", "doing", "done", "left_out", "why"

_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|well|please|now|oh)[, ]+)*(?:(?:vox|box|fox)\b[, ]*)?(?:(?:so|and|tell me|can you tell me|remind me)[, ]+)*")
_FOR_ME = r"(?: (?:out )?for)?(?: me| us)?"
_NOW = r"(?: (?:right now|now|at the moment|currently|these days|today|still|at present))*"
_SINCE = r"(?: (?:while i was (?:away|gone|out|asleep|offline)|when i was (?:away|gone|out)|since (?:\w+ ?){1,4}|today|lately|recently|this (?:morning|week|afternoon)|all (?:day|week)|overnight|so far))*"
_WATCH = r"(?:watching|monitoring|tracking|looking (?:out )?for|looking out|keeping an eye on|keeping an eye out|keeping watch|on the lookout)"

_ASKS = tuple((kind, re.compile(rf"^(?:{pattern})$")) for kind, pattern in (
    (WATCHING, rf"(?:what|who|which \w+)(?: exactly| else)? (?:are|re|is it) you{_NOW} {_WATCH}{_FOR_ME}{_NOW}"),
    (WATCHING, rf"what (?:is|are|s) (?:it )?you(?:'re| are){_NOW} {_WATCH}{_FOR_ME}{_NOW}"),
    (WATCHING, rf"(?:are|re) you{_NOW} {_WATCH}(?: anything| something| that| it| this| them| the news| .{{2,60}})?{_FOR_ME}{_NOW}"),
    (WATCHING, r"(?:are|re) you (?:still )?on (?:it|that|this|the case)(?: still)?|(?:is|are) (?:the|my|that|your|any) watch(?:es)? (?:still )?(?:on|running|active|going)(?: still)?"),
    (WATCHING, r"(?:list|show|show me|read(?: me)?|what are) (?:all )?(?:my|your|the) watches|how(?: is|'s| are)(?: the| my| your) watch(?:es)?(?: going| doing| coming along)?"),
    (WATCHING, r"(?:is there |have you (?:seen|found) |did you (?:see|find) )?any (?:sign|hint|news)(?: yet| so far)*(?: (?:on|from|about) (?:my|the|your) watch(?:es)?)?(?: yet)?"),
    (DOING, rf"what are you{_NOW} (?:working on|busy with|up to for|doing for)(?: me| us)?{_NOW}|what(?:'s| is) on your plate{_NOW}"),
    (DOING, rf"are you{_NOW} (?:working on|doing) (?:anything|something){_FOR_ME}{_NOW}"),
    (DONE, rf"what have you (?:been (?:doing|working on|up to)|done|been busy with){_FOR_ME}{_SINCE}"),
    (DONE, rf"what did you (?:do|get done){_FOR_ME}{_SINCE}"),
    (LEFT_OUT, r"what (?:did you|have you) (?:leave out|left out|skip|skipped|not tell me|ignore|ignored|dismiss|dismissed)(?: .{0,40})?"),
    (WHY, r"why (?:did|do|have) you (?:tell|told|notify|notified|alert|alerted|wake|woken) me(?: (?:this|that|about (?:this|that|it)))?"),
))


def asked(text: str) -> str | None:
    """Which question about its work this is, or None."""
    plain = re.sub(r"\s+", " ", text.replace("’", "'").lower()).strip(" .!?,")
    plain = _LEAD.sub("", plain).strip(" ,")
    return next((kind for kind, pattern in _ASKS if pattern.match(plain)), None)
