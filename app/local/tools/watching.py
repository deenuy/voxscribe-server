"""The records of a news watch (VOX-WCH, app/local/responsibilities/). Beside builtin.py, which lists them with all others.

`watch.start`, `watch.stop` and `watch.change` leave a receipt, so that the turn that did it may say so. `watch.look` is the only one that
leaves the machine: one request to one source, with the words of the subject and the event, or with none for a feed that is the same for everyone.
"""
from __future__ import annotations

WATCH_START = "watch.start"
WATCH_STOP = "watch.stop"
WATCH_CHANGE = "watch.change"
WATCH_LOOK = "watch.look"
SENDS = "The company or person and the event you asked for, to the news sources it named"

_ID = {"type": "string", "maxLength": 64}


def _record(name: str, summary: str, args: dict, result: dict, lines: tuple[str, ...], *, store: tuple = (), hashed: tuple = (),
            readback: str = "", remote: bool = False) -> dict:
    templates = dict(zip(("success", "failure", "timeout", "refused", "invalid"), lines, strict=True))
    return {
        "name": name,
        "summary": summary,
        "args": {"type": "object", "properties": args, "required": list(args), "additionalProperties": False},
        "result": {"type": "object", "properties": result, "required": list(result), "additionalProperties": False},
        "side_effect": "read" if remote else "write",
        "confirm": "none" if remote else "ask" if readback else "announce",
        "modes": ["personal"],
        "network": "remote" if remote else "none",
        "lane": "delegate" if remote else "fast",
        "timeout_ms": 60_000 if remote else 3_000,
        "templates": templates | ({"readback": readback} if readback else {}),
        "audit": {"store": list(store), "hash": list(hashed)},
        "untrusted_result": remote,
        "private_result": False,
        "sends_composed_text": remote,
    }


WATCH_RECORDS: tuple[dict, ...] = (
    _record(WATCH_START, "Watch the news for one event until it is confirmed, and tell the person at the first sign.",
            {"text": {"type": "string", "maxLength": 300}, "every_s": {"type": "integer", "minimum": 1, "maximum": 7 * 86400}},
            {"id": _ID}, ("I've saved that watch.", "I could not save that, so nothing has started.", "I'm not sure that was saved.",
                          "I can't keep watches here.", "I couldn't take that as asked."),
            store=("every_s",), hashed=("text",), readback="News of {text}. Shall I?"),
    _record(WATCH_STOP, "End one watch, or let it rest.", {"id": _ID, "state": {"type": "string", "maxLength": 9, "enum": ["cancelled", "paused"]}},
            {"id": _ID}, ("I've stopped that watch.", "I could not stop that just now.", "I'm not sure that it stopped.", "I can't keep watches here.",
                          "I couldn't tell which one you mean."), store=("id", "state")),
    _record(WATCH_CHANGE, "Take up a watch again, or change how often it looks and whether it may make a sound in quiet hours.",
            {"id": _ID, "what": {"type": "string", "maxLength": 10, "enum": ["resumed", "every", "wakes", "feed"]}},
            {"id": _ID}, ("I've changed that watch.", "I could not change that just now.", "I'm not sure that it changed.", "I can't keep watches here.",
                          "I couldn't change that as asked."), store=("id", "what")),
    _record(WATCH_LOOK, "Look once at one news source for what is watched.",
            {"source": {"type": "string", "maxLength": 40}, "words": {"type": "string", "maxLength": 300}},
            {"result_count": {"type": "integer", "minimum": 0, "maximum": 1000}},
            ("I looked.", "That source did not answer.", "That source took too long.", "I can't look things up online here.", "I couldn't look there."),
            store=("source",), hashed=("words",), remote=True),
)
