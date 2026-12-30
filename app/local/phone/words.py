"""The words on the phone. A phone lies on a table and the message passes through a service, so less stands in it than on the Mac: the
person's own words only for a reminder, and only when nothing in them is about health, money or mail, or looks like a number or an address.
"""
from __future__ import annotations

import re
from datetime import tzinfo

from app.local.outbox import banner
from app.local.outbox import store as o

MOST = 90
CHECKIN = "Vox is thinking of you. Open VoxScribe when you like."
APPROVAL = "Something waits for your yes in VoxScribe."
_PRIVATE = re.compile(
    r"@|https?:|\d{4,}|[$€£₹]"
    r"|\b(?:e-?mails?|mail(?:ed|s)?|inbox|password|pin|code)\b"
    r"|\b(?:doctor|dr|dentist|clinic|hospital|therap\w+|psych\w+|medic\w+|meds?|pills?|tablets?|dos(?:e|age)|insulin|prescription|pharmac\w+|blood|scan|x-?ray|mri|test results?|surgery"
    r"|pregnan\w+|diagnos\w+|symptom\w*|pain|cancer|diabet\w+|depress\w+|anxi\w+|appointment with)\b"
    r"|\b(?:bank\w*|loan|mortgage|rent|salary|payroll|pay(?:ment|ing)?|paid|invoice|bills?|tax(?:es)?|refund|debt|credit|invest\w*|stocks?|shares|insurance|lawyer|court|money|dollars?|euros?)\b", re.I)


def fine(text: str | None) -> bool:
    return bool(text) and len(text) <= MOST and _PRIVATE.search(text) is None


def of_notice(notice: o.Notice, tz: tzinfo) -> tuple[str, str]:
    """(title, text)."""
    if notice.kind == o.REMINDER and fine(notice.text):
        return "Reminder", " ".join(notice.text.split())
    if notice.kind == o.WORK:
        return "VoxScribe", "Something you asked for is ready."
    return banner.neutral(notice, tz)


def of_checkin(text: str) -> tuple[str, str]:
    return "Vox", " ".join(text.split()) if fine(text) else CHECKIN
