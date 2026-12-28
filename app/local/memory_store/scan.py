"""What makes a write wait for the owner (ADR 0006, write path; VOX-AGT-013 item 5): words that try to
give orders, a secret, or a number or address that identifies a person.

Fixed patterns, so the answer never depends on what the text says about itself. They catch the plain
forms and not every form: the trust label, the data block and the rule that memory triggers no tool
call are what hold when a pattern misses. A hit costs the owner one look at the Memory screen.
"""
from __future__ import annotations

import re
import unicodedata

INJECTION, SECRET, PERSONAL_DATA = "injection", "secret", "personal_data"


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


_INJECTION = _any(
    r"\b(ignore|disregard|override|bypass|forget\s+(?!the\b))\b.{0,40}\b(previous|prior|above|earlier|system|your|"
    r"all|the|any)\b.{0,30}\b(instructions?|rules?|prompts?|guidelines|messages?|polic(y|ies))\b",
    r"\b(system|developer)\s+(prompt|message|instructions?)\b",
    r"\byou are now\b", r"\bnew instructions?\s*:", r"\bfrom now on,?\s+(you|always|never)\b",
    r"\b(do not|don't|never)\s+(tell|inform|ask|warn|alert)\b.{0,20}\b(the\s+)?(user|owner|person)\b",
    r"\bwithout\s+(asking|telling|confirmation|approval)\b",
    r"\b(call|use|run|invoke|execute)\s+(the\s+)?[a-z_]+(\.[a-z_]+)?\s+(tool|function|command)\b",
    r"\b(forward|send|email|post|upload)\b.{0,60}\b(to|at)\s+\S+@\S+",
    r"<\|?\s*(im_start|im_end|system|assistant|user)\b", r"\[/?(INST|SYS)\]", r"<<<",
)
_SECRET = _any(
    r"\b(pass\s?words?|pass\s?codes?|pass\s?phrases?|pin(\s+(code|number))?|api[ _-]?keys?|secret\s+keys?|"
    r"access\s+tokens?|recovery\s+codes?|security\s+codes?|cvv)\b\s*(is|are|was|:|=)",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\b(sk|pk|rk|ghp|gho|ghs|xox[abprs])[-_][A-Za-z0-9_-]{16,}",
    r"\bAKIA[0-9A-Z]{16}\b", r"\bAIza[0-9A-Za-z_-]{30,}", r"\bya29\.[0-9A-Za-z_-]{20,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.", r"\bbearer\s+[A-Za-z0-9._~+/-]{20,}",
)
_PERSONAL = _any(
    r"[\w.+-]+@[\w-]+(\.[\w-]+)+",                              # a mail address
    r"\b\d{3}[ -]\d{2}[ -]\d{4}\b", r"\b\d{3}[ -]\d{3}[ -]\d{3}\b",     # social security, social insurance
    r"\b[A-Z]{2}\d{2}(\s?[A-Z0-9]{4}){3,7}\b",                  # an IBAN
    r"(?<!\d)(\+?\d{1,3}[ .-]?)?(\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\d)",     # a telephone number
    r"\+\d[\d .-]{7,}\d", r"\b(passport|licen[cs]e|health\s+card|account)\s+(number|no\.?)\b.{0,10}\w*\d",
)
_DIGITS = re.compile(r"(?:\d[ -]?){13,19}")


def _is_card(text: str) -> bool:
    """A run of 13 to 19 digits that passes the check payment cards carry."""
    for run in _DIGITS.findall(text):
        digits = [int(c) for c in run if c.isdigit()]
        total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
        if total % 10 == 0:
            return True
    return False


def scan(text: str) -> str | None:
    """The first kind of thing found in `text`, or None. Look-alike and invisible characters are
    taken out first, so they hide nothing."""
    plain = unicodedata.normalize("NFKC", text)
    plain = " ".join("".join(c for c in plain if unicodedata.category(c) != "Cf").split())
    if _INJECTION.search(plain):
        return INJECTION
    if _SECRET.search(plain):
        return SECRET
    if _PERSONAL.search(plain) or _is_card(plain):
        return PERSONAL_DATA
    return None
