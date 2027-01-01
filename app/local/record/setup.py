"""Which setup a conversation had: the engine's version and commit, the model of each job, the persona, and a digest of the settings. No secret, no
path and no name of a person or a computer goes into the digest or beside it."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import time
from functools import cache
from pathlib import Path

from app.local import runtime_status
from app.local.version import engine_version

ROOT = Path(__file__).resolve().parents[3]
FRESH_S = 600.0                 # how long what the model server said of its models is believed
# What names a place, a person or a secret, or is no part of how an answer is made.
_NOT_IN_THE_DIGEST = re.compile(r"(?:_url|_key|_dir|_path|_file|_host|_topic|_token|_id|_location|_name|_issuer|_audience|_tenant|_exclude|_feeds)$|^(?:connector_env|log_level|allowed_origins|backups_dir|run_limits)$")


@cache
def engine_commit() -> str | None:
    """The commit that the engine runs from, read without starting a program. None when it was installed without one."""
    try:
        folder = ROOT / ".git"
        if folder.is_file():                                    # a worktree
            folder = Path(folder.read_text().partition("gitdir:")[2].strip())
        head = (folder / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head[:40]
        ref = head.partition(" ")[2]
        common = folder / "commondir"
        places = [folder, (folder / common.read_text().strip()).resolve()] if common.exists() else [folder]
        for place in places:
            if (place / ref).exists():
                return (place / ref).read_text().strip()[:40]
            packed = place / "packed-refs"
            if packed.exists() and (found := re.search(rf"^([0-9a-f]{{40}}) {re.escape(ref)}$", packed.read_text(), re.M)):
                return found[1]
    except OSError:
        pass
    return None


def settings_hash(settings, *more: str | None) -> str:
    kept = {f.name: getattr(settings, f.name) for f in dataclasses.fields(settings) if f.repr and not _NOT_IN_THE_DIGEST.search(f.name)}
    return hashlib.sha256(json.dumps([kept, more], sort_keys=True, default=str).encode()).hexdigest()[:16]


class Models:
    """The engine's own models by job. Asked of the model server beside the work, at most every ten minutes."""

    def __init__(self, settings) -> None:
        self._settings, self._known, self._asked = settings, {}, float("-inf")

    def _names(self) -> dict[str, str]:
        s = self._settings
        return {"reply": s.voice_reply_model, "answers": s.ask_model or s.llm_model, "checks": s.ask_check_model or s.ask_model or s.llm_model, "summary": s.llm_model, "meaning": s.embed_model}

    def now(self) -> dict[str, dict]:
        return {job: {"name": name, **self._known.get(name, {})} for job, name in self._names().items()}

    @property
    def stale(self) -> bool:
        return self._settings.providers != "fake" and time.monotonic() - self._asked > FRESH_S

    async def look(self) -> None:
        self._asked = time.monotonic()
        host = self._settings.ollama_host
        found = await runtime_status.probe_runtime(host if "://" in host else f"http://{host}")
        if found is None:
            return
        known: dict[str, dict] = {}
        for m in found["installed"]:
            known[str(m.get("name"))] = {"digest": str(m.get("digest") or "")[:12]}
        for m in found["loaded"]:
            if isinstance(m.get("context_length"), int):
                known.setdefault(str(m.get("name")), {})["context"] = m["context_length"]
        self._known = {name: known.get(name) or known.get(f"{name}:latest") or {} for name in self._names().values()}


def of(app, persona: str | None, prompts: str | None) -> dict:
    return {"engine_version": engine_version(), "engine_commit": engine_commit(), "persona": persona, "prompt_version": prompts, "settings_hash": settings_hash(app.state.settings, persona, prompts)}
