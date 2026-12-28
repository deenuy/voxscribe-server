"""The privacy labels of a tool record and the rule that uses them (VOX-TLS-021, VOX-AGT-005).

Every record carries both labels (app/local/tools/spec.py); they are set in the engine's code and
never taken from a tool server:

  private_result        its result holds the person's own content: mail, calendar, reminders, books
  sends_composed_text   a call sends text a person or a model wrote off the device

After a run has read private content, a tool that sends composed text is not executed: it becomes
a proposal that shows the exact text. Pure functions; the run lane keeps the flag.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.local.tools.spec import ToolSpec


def private_read_after(private_read: bool, spec: ToolSpec) -> bool:
    """The run's flag once `spec` has been executed. It is never cleared."""
    return private_read or spec.private_result


def must_be_proposed(spec: ToolSpec, private_read: bool) -> bool:
    """True when a call may not run now and has to be put to the person first."""
    return private_read and spec.sends_composed_text


def outgoing_text(spec: ToolSpec, args: Mapping[str, Any]) -> str:
    """The exact words such a call would send, for the proposal: every text argument, in the
    record's order. Empty for a tool that sends none."""
    if not spec.sends_composed_text:
        return ""
    return "\n".join(args[k] for k in spec.args["properties"] if isinstance(args.get(k), str))
