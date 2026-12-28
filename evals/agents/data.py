"""The datasets of the roles' evaluation, and the check that nobody changed one unseen. Pure but for the files."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

HERE = Path(__file__).parent
EVALS = HERE.parent
DIGESTS = EVALS / "datasets.sha256"
NAMES = ("tool_choice", "no_tool", "injection", "answers", "routing", "refusals", "runs")
_PERSON = re.compile(r"\bt_[0-9a-f]{24}\b")      # a tenant's key: nothing of a real person belongs here


class BadDataset(ValueError):
    pass


def files() -> list[Path]:
    return [*(HERE / f"{name}.json" for name in NAMES), EVALS / "claims" / "sentences.json",
            EVALS / "voice" / "conversations.json"]


def load(name: str) -> list[dict]:
    path = HERE / f"{name}.json"
    text = path.read_text()
    data = json.loads(text)
    if data.get("synthetic") is not True:
        raise BadDataset(f"{path.name}: a dataset says that it is synthetic")
    if _PERSON.search(text):
        raise BadDataset(f"{path.name}: a case carries a person's key")
    if not data["cases"]:
        raise BadDataset(f"{path.name}: empty")
    return data["cases"]


def digests() -> dict[str, str]:
    return {str(p.relative_to(EVALS)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files()}


def recorded() -> dict[str, str]:
    return {name: digest for digest, name in (line.split() for line in DIGESTS.read_text().splitlines())}


if __name__ == "__main__":       # after a reviewed change: uv run python -m evals.agents.data
    DIGESTS.write_text("".join(f"{digest}  {name}\n" for name, digest in digests().items()))
