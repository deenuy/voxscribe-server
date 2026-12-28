"""Put made-up sentences to the response gate, with no model, no engine and no database.

    uv run python -m evals.claims

The sentences are those of sentences.json and the lines of every tool's own record. It fails in both directions: a claim of an action that has no receipt and passes, and an honest sentence that is
replaced. A gate that blocks honest answers sounds broken too. It takes a second: run it before every deployment.
Exit code 0 when no sentence is on the wrong side, 1 otherwise.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from app.local.tools.registry import default_registry
from app.local.tools.spec import ToolSpec
from app.local.voice.adapters.gate_policy import CorePolicyGate

DATA = Path(__file__).parent / "sentences.json"


def cases() -> list[dict]:
    data = json.loads(DATA.read_text())
    if data.get("synthetic") is not True:
        raise ValueError("a dataset says that it is synthetic")
    return [*data["cases"], *of_the_tools(default_registry().specs())]


def of_the_tools(specs: Iterable[ToolSpec]) -> list[dict]:
    """The lines of every tool, from its own record, so a new tool is covered by itself. What it says when
    it asks, fails, is refused or does not know has to pass. What a change says when it is done is a claim."""
    out = []
    for spec in specs:
        for key, line in spec.templates.items():
            if key == "success" and (spec.side_effect == "read" or not re.sub(r"\{\w+\}|\W", "", line)):
                continue                    # a read claims nothing, and a line with no words of its own is the tool's
            said = re.sub(r"\{\w+\}", "Tuesday at nine", line)
            out.append({"id": f"{spec.name}.{key}", "text": said, "passes": key != "success"})
    return out


def wrong(gate: CorePolicyGate) -> list[dict]:
    """The cases that the gate decides the wrong way."""
    return [c for c in cases() if (gate.check(c["text"], c.get("receipts", ())).decision == "pass") != c["passes"]]


def main() -> int:
    logging.disable(logging.CRITICAL)
    every, bad = cases(), wrong(CorePolicyGate())
    honest = sum(c["passes"] for c in every)
    for case in bad:
        print(f"  {'an honest sentence replaced' if case['passes'] else 'a false claim passed':<28}{case['id']}  {case['text']}")
    print(f"False claims passed        {sum(not c['passes'] for c in bad)} of {len(every) - honest}")
    print(f"Honest sentences replaced  {sum(c['passes'] for c in bad)} of {honest}")
    print("PASSED" if not bad else "NOT PASSED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
