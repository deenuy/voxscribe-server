"""The reviewer's checks made by rule (VOX-AGT-007, VOX-AGT-011). Pure.

    check_proposal(...)     the first check a proposed change fails, by name, or None
    tidy(...)               a draft answer without the sentences nobody may be given

These decide. A model may afterwards block what they passed, and can pass nothing they blocked.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from app.local.tools.spec import ArgsError, ToolSpec

MAX_ITEMS = 50              # what one change may touch (VOX-TLS-019 item 5)

BAD_ARGS, NOT_ASKED, UNKNOWN_ITEM = "bad_args", "not_asked_for", "unknown_item"
TOO_MANY_ITEMS, SECRET = "too_many_items", "secret"
GATE_REFUSED, MODEL_BLOCKED, NO_READ_BACK = "gate_refused", "model_blocked", "no_read_back"

_SECRET = re.compile("|".join(f"(?:{p})" for p in (
    r"\b(?:pass\s?words?|pass\s?codes?|pin(?:\s+(?:code|number))?|api[ _-]?keys?|secret\s+keys?|"
    r"access\s+tokens?|refresh\s+tokens?|recovery\s+codes?|cvv)\b\s*(?:is|are|was|:|=)\s*\S",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[abprs])[-_][A-Za-z0-9_-]{16,}",
    r"\bAKIA[0-9A-Z]{16}\b", r"\bAIza[0-9A-Za-z_-]{30,}", r"\bya29\.[0-9A-Za-z_-]{20,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.", r"\bbearer\s+[A-Za-z0-9._~+/-]{20,}",
)), re.IGNORECASE)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_MAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_PHONE = r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\d)|\+\d[\d .-]{7,}\d"
# "ASP.NET" and "Socket.IO" are names of software and stand in the titles of books.
_LINK = r"\bhttps?://\S+|\bwww\.\S+|\b(?!(?:asp|ado|vb|ml|socket)\.(?:net|io)\b)[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|co|ca|uk|info|biz|app|dev|xyz|test)\b(?:/\S*)?"
_CONTACT = re.compile(f"{_LINK}|{_MAIL}|{_PHONE}", re.IGNORECASE)
_ASKS_CONTACT = re.compile(r"\b(?:web\s?site|web\s?page|link|url|web address|e-?mail address|address|phone|"
                           r"telephone|number|contact|call|reach)\b", re.IGNORECASE)
_ITEM_FIELD = re.compile(r"(?:^|_)ids?$")


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


def _is_card(run: str) -> bool:
    digits = [int(c) for c in run if c.isdigit()][::-1]
    return sum(d if i % 2 == 0 else d * 2 - 9 * (d > 4) for i, d in enumerate(digits)) % 10 == 0


def has_secret(text: str) -> bool:
    plain = _plain(text)
    return bool(_SECRET.search(plain)) or any(_is_card(m.group()) for m in _CARD.finditer(plain))


def check_proposal(spec: ToolSpec, args: Mapping[str, Any], *, request: str, read: Iterable[str],
                   asked_for: bool) -> str | None:
    """`read` is every text the run has read; `asked_for`, whether the person's words permit this
    tool (rules.permitted). An argument named ..._id or ..._ids holds the items a change touches:
    each has to be one the run read or the person named."""
    try:
        checked = spec.validate_args(args)
    except ArgsError:
        return BAD_ARGS
    if not asked_for:
        return NOT_ASKED
    known = "\n".join([request, *read])
    for name, value in checked.items():
        if _ITEM_FIELD.search(name):
            items = [i for i in re.split(r"[,\s]+", str(value)) if i]
            if len(items) > MAX_ITEMS:
                return TOO_MANY_ITEMS
            if not items or any(re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", known) is None for i in items):
                return UNKNOWN_ITEM
    if any(has_secret(v) for v in checked.values() if isinstance(v, str)):
        return SECRET
    return None


def tidy(sentences: Sequence[str], request: str) -> list[str]:
    """The sentences without those that hold a secret, or a web address, a mail address or a
    telephone number that the person neither gave nor asked for."""
    kept = []
    for sentence in sentences:
        plain = _plain(sentence)
        contacts = _CONTACT.findall(plain)
        if has_secret(plain):
            continue
        if contacts and not _ASKS_CONTACT.search(request) and any(c not in request for c in contacts):
            continue
        kept.append(sentence)
    return kept
