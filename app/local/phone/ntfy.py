"""One message to ntfy (https://docs.ntfy.sh/publish/). The address, the topic and a token come from the settings and are in no log.

Whoever knows the topic of a public server reads what is sent to it: it is as good as a password. A server of one's own may ask for a token.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.local.egress import gate

TIMEOUT_S = 8.0
TRANSPORT: httpx.AsyncBaseTransport | None = None
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
NORMAL, SOFT = 3, 2             # 2 makes no sound


def ready(settings) -> bool:
    """An address and a topic that can be used. Without https only on this machine."""
    url, topic = getattr(settings, "ntfy_url", ""), getattr(settings, "ntfy_topic", "")
    if not url or not _TOPIC.match(topic or ""):
        return False
    try:
        at = urlsplit(url)
        return bool(at.hostname) and at.username is None and (at.scheme == "https" or at.scheme == "http" and at.hostname in ("127.0.0.1", "localhost", "::1"))
    except ValueError:
        return False


async def send(settings, title: str, text: str, *, soft: bool = False) -> str | None:
    """None when the server took it, else a code."""
    token = getattr(settings, "ntfy_token", "")
    try:
        async with gate.client(gate.PHONE, to=urlsplit(settings.ntfy_url).hostname or "", secrets=(settings.ntfy_topic, token), timeout=TIMEOUT_S, transport=TRANSPORT, headers={"Authorization": f"Bearer {token}"} if token else {}) as client:
            answer = await client.post(settings.ntfy_url.rstrip("/") + "/", json={"topic": settings.ntfy_topic, "title": title, "message": text, "priority": SOFT if soft else NORMAL})
        return None if answer.status_code == 200 else f"http_{answer.status_code}"
    except httpx.HTTPError as exc:
        return type(exc).__name__
