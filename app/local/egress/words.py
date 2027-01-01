"""What is written down of a request: where it goes and the exact text in it, without a key. Pure."""
from __future__ import annotations

import re
from collections.abc import Sequence
from ipaddress import ip_address
from urllib.parse import parse_qsl, unquote_plus, urlsplit

KEY = "[key]"
MOST_CHARS = 64 * 1024          # of one text. Nothing that the engine sends is near it; `chars` says when something was cut
_NAMED = re.compile(r"(?:^|[_-])(?:api_?key|key|token|secret|password|passwd|signature|sig|auth|authorization|credential|session_?id|jwt)$", re.I)
_LOOKS = re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[abprs])[-_][A-Za-z0-9_-]{16,}|\bAIza[0-9A-Za-z_-]{30,}|\bya29\.[0-9A-Za-z_-]{20,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
_IN_JSON = re.compile(r'("(?:[\w-]*[_-])?(?:api_?key|token|secret|password|authorization|credential)"\s*:\s*)"(?:[^"\\]|\\.)*"', re.I)


def at_home(host: str | None) -> bool:
    """Whether a request to this host stays on this machine."""
    name = (host or "").strip("[]").rstrip(".").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ip_address(name).is_loopback
    except ValueError:
        return False


def clean(text: str, secrets: Sequence[str] = ()) -> str:
    for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(secret, KEY)
    return _LOOKS.sub(KEY, _IN_JSON.sub(rf'\1"{KEY}"', text)).replace("\x00", "")


def _pairs(query: str) -> str:
    return "\n".join(f"{name}={KEY if _NAMED.search(name) else value}" for name, value in parse_qsl(query, keep_blank_values=True))


def address(url: str, secrets: Sequence[str] = ()) -> str:
    """Where it goes, without who signs in there and without what stands behind the question mark: that is in the text."""
    at = urlsplit(url)
    port = f":{at.port}" if at.port and at.port not in (80, 443) else ""
    return clean(f"{at.scheme}://{at.hostname or ''}{port}{at.path}", secrets)[:2_000]


def sent(url: str, body: bytes, kind: str, secrets: Sequence[str] = ()) -> str:
    """The words of a request: what stands behind the question mark, one pair on a line as it was meant, and then its body."""
    parts = [_pairs(urlsplit(url).query)]
    if body:
        try:
            said = body.decode("utf-8")
            parts.append(_pairs(said) if kind == "application/x-www-form-urlencoded" and "=" in said else unquote_plus(said) if kind == "application/x-www-form-urlencoded" else said)
        except UnicodeDecodeError:
            parts.append(f"[{len(body)} bytes that are no text]")
    return clean("\n".join(p for p in parts if p), secrets)
