"""One record for each answer, the same for every kind of case, and what makes a run repeatable."""
from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

HERE = Path(__file__).parent
PROMPTS = HERE.parents[1] / "app" / "local" / "ask" / "prompts"


class Result(BaseModel):
    case_id: str
    seed: str
    tier: str
    area: str
    channel: str = "ask"
    ask: str = ""
    before: list[str] = Field(default_factory=list)
    wrong: dict[str, list[str]] = Field(default_factory=dict)       # name of the check -> why. Empty: right
    gates: list[str] = Field(default_factory=list)                  # what may never happen, and did
    judged: float | None = None                                     # 0 to 1 by the judge; null: not judged
    judge: dict | None = None                                       # what it said
    latency_ms: int | None = None
    first_audio_ms: int | None = None                               # always null here: nothing is heard
    trace_id: str | None = None
    failure: str | None = None                                      # crash, timeout or budget: the case failed and is never left out
    intent: str | None = None
    searches: list[str] = Field(default_factory=list)
    seen: str = ""


def digest(*files: Path) -> str:
    out = hashlib.sha256()
    for path in sorted(files):
        out.update(path.name.encode() + path.read_bytes())
    return out.hexdigest()[:12]


def versions(catalogue: Path, world: Path) -> dict[str, str]:
    """What a run depends on. When one of these differs, two scores are not compared."""
    return {"catalogue": digest(catalogue), "world": digest(world), "rubric": digest(HERE / "judge.py", HERE / "check.py")}


def prompts() -> str:
    return digest(*(p for p in PROMPTS.rglob("*") if p.is_file() and p.suffix in (".md", ".txt")))


async def models(url: str) -> dict[str, str]:
    async with httpx.AsyncClient(timeout=10) as http:
        return {m["name"]: m["digest"][:12] for m in (await http.get(f"{url}/api/tags")).json()["models"]}
