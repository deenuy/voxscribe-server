"""Why a source was not looked at, in one true sentence. Code writes it, never a model.

The codes are those of GET /v1/tools (app/local/tools/listing.py) and of the tool runtime's audit rows. A code that is
not here gets the sentence of its state.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from app.local.egress import gate

# Nobody has set it up yet, or its part on this machine is not there.
_NOT_SET_UP = frozenset({"no_secret", "not_configured", "helper_absent", "off", "unknown_provider", "not_installed", "keychain_unavailable"})

_SAY = {
    "credential_refused": "The {name} connector did not accept its key, so it was not used. You can enter the key again in Tools.",
    "key_lost": "The key of the {name} connector cannot be read any more, so it was not used. You can enter it again in Tools.",
    "tool_changed": "The {name} connector changed since it was approved, so it was not used. You can look at the change in Tools.",
    "tool_missing": "Part of the {name} connector is missing, so it was not used. You can see it in Tools.",
    "not_permitted": "macOS does not let VoxScribe read this yet: {name}. You can allow it in Tools.",
    "not_this_person": "{name} belongs to another person on this engine, so it was not used.",
    "privacy_offline": "{name} was not used, because your privacy setting keeps everything offline.",
    "mode_not_allowed": "This product does not include {name}.",
    "mode_restricted": "This product does not include {name}.",
    "profile_network_off": "{name} was not used, because this product uses nothing outside the engine.",
    "device_away": "{name} is on your own Mac, and VoxScribe is not open there, so it was not looked at.",
    "too_old": "{name} needs a newer version on your Mac, so it was not looked at.",
    "not_trusted": "{name} on your Mac is not the version its maker signed, so it was not used.",
    "helper_untrusted": "The engine did not accept the helper app for {name}, so it was not used. Restarting the helper app may help.",
    "allowance_used": "{name} has given all the text it allows for one day. It could not be read further for this answer.",
    "too_many_calls": "{name} was asked too often in the last minute. It could not be read further for this answer.",
    "timeout": "{name} took too long to answer, so it was not searched to the end.",
    "too_slow": "{name} took too long to answer, so it was not searched to the end.",
    "wrong_address": "The engine did not find {name} at its address, so it was not looked at. You can see it in Tools.",
    "not_running": "{name} is not running now, so it was not looked at.",
    "unreachable": "{name} does not answer now, so it was not looked at.",
    "bad_answer": "{name} gave an answer that the engine does not know, so it was not used.",
    "time_not_read": "I could not tell which days you mean, so I did not look in {name}. Try words like today, tomorrow or next week.",
    "not_in_ask": "Ask cannot look in {name} yet. You can ask the assistant instead.",
}
_NOT_SET_UP_LINE = "The {name} connector is not configured. You can set it up in Tools."
_STATE = {"off": "{name} is turned off, so it was not used. You can see it in Tools.",
          "needs_setup": _NOT_SET_UP_LINE,
          "not_available": "{name} is not available on this engine."}
_FAILED = "{name} did not work just now, so it was not searched to the end."

ONLY_READS = "I can't do that here. I can add an event or a reminder, after your yes. I don't move or cancel events, and I don't send messages. To cancel a reminder, tell the assistant."
OUT_OF_TIME = "The time for one answer ran out, so this one rests on what was found until then."


@dataclass(frozen=True)
class Notice:
    """What the person is told beside the answer. `tool` is the id of the page to open; None: there is none."""

    code: str
    text: str
    name: str | None = None
    tool: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def plain(code: str | None) -> str | None:
    """A code of the audit row without what follows its first colon."""
    return code.partition(":")[0] if code else None


def about(tool: str, name: str, code: str | None, state: str | None = None) -> Notice:
    if code == gate.NOT_RECORDED:           # nothing is wrong with the source
        text = gate.LINE
    elif code in _NOT_SET_UP:
        text = _NOT_SET_UP_LINE
    else:
        text = _SAY.get(code or "") or _STATE.get(state or "") or _FAILED
    return Notice(code or state or "failed", text.format(name=name), name, tool)


def no_connector(named: str) -> Notice:
    return Notice("no_connector", f"VoxScribe has no connector for {named}, so it could not look there.", named, None)


def is_set_up(code: str | None, state: str) -> bool:
    return state == "ready" or not (state == "needs_setup" or code in _NOT_SET_UP)
