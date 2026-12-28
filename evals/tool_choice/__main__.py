"""How often a request reaches the right tool: by the rules alone, and with the offer that is made when no rule hears it.

    uv run python -m evals.tool_choice --host http://127.0.0.1:11434 --model llama3.2 [--set held_out]

The sentences are invented. The set `dev` may be looked at while the instructions are written; `held_out` is only scored.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.local.turns import offers

SENTENCES = Path(__file__).with_name("sentences.json")


def by_rule(text: str) -> str | None:
    """The tool the rules give a sentence, as this suite names it."""
    from app.local.chief_of_staff import words as chief
    from app.local.memory_store import voice as memory
    from app.local.tools import builtin as b
    from app.local.tools import calc
    from app.local.voice import apple_dialog, delegate_lane, reminder_dialog, things_dialog

    if (t := things_dialog.match(text)) is not None:
        return "things_costs" if t.cost else "things_add" if t.tool == b.THINGS_ADD else "things_list"
    if (a := apple_dialog.match(text)) is not None:
        return {b.APPLE_EVENTS: "calendar_read", b.APPLE_CREATE_EVENT: "calendar_add"}.get(a.tool, "reminder_list")
    if (r := reminder_dialog.match_intent(text)) is not None:
        return {"set_reminder": "reminder_set", "list_reminders": "reminder_list", "set_timer": "timer_set"}.get(r, r)
    if memory.match_remember(text) is not None:
        return "memory_save"
    if (c := chief.asks_commitments(text)) is not None:
        return "promises" if c[0] == "i_owe" else "waiting"
    if chief.asks_brief(text) is not None:
        return "brief"
    if calc.match(text) is not None:
        return "calculator"
    from app.local.tool_graphs import weather
    if weather.GRAPH.asks(SimpleNamespace(state=SimpleNamespace(settings=None)), text) is not None:
        return "weather"
    if delegate_lane.delegation_signal(text):
        return "web_search"
    return None


async def score(cases: dict[str, list[str]], host: str, model: str, embed_model: str) -> tuple[list, list[float]]:
    async with httpx.AsyncClient(timeout=120) as client:
        async def embed(texts: list[str]) -> list[list[float]]:
            r = await client.post(f"{host}/api/embed", json={"model": embed_model, "input": texts})
            r.raise_for_status()
            return r.json()["embeddings"]

        chooser = offers.Chooser(embed, lambda system, text, shape: offers.pick(host, model, system, text, shape, timeout_s=60))
        await chooser.learn()
        rows, times = [], []
        for wanted, texts in cases.items():
            for text in texts:
                rule, began = by_rule(text), time.monotonic()
                found = None if rule else await chooser.choose(text)
                if not rule:
                    times.append((time.monotonic() - began) * 1000)
                rows.append((wanted, text, rule, found))
    return rows, times


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="http://127.0.0.1:11434")
    p.add_argument("--model", default="llama3.2")
    p.add_argument("--embed-model", default="nomic-embed-text")
    p.add_argument("--set", default="dev", choices=("dev", "held_out"))
    p.add_argument("--show", action="store_true", help="the sentences that went wrong; not for held_out, or it is no longer held out")
    a = p.parse_args()
    rows, times = asyncio.run(score(json.loads(SENTENCES.read_text())[a.set], a.host, a.model, a.embed_model))
    asks, talk = [r for r in rows if r[0] != "none"], [r for r in rows if r[0] == "none"]
    offered = [r for r in rows if r[3] is not None]
    rules = sum(r[2] == r[0] for r in asks)
    right = sum(r[3].kind == r[0] for r in offered)
    print(f"{a.set} model={a.model} embeddings={a.embed_model}: {len(asks)} requests, {len(talk)} other sentences")
    print(f"right tool by rule         {rules} of {len(asks)}")
    print(f"right tool by rule or offer {rules + right} of {len(asks)}")
    print(f"offers made {len(offered)}: right {right}, wrong tool {sum(r[0] not in ('none', r[3].kind) for r in offered)}, "
          f"to talk {sum(r[0] == 'none' for r in offered)}")
    print(f"rule took it for another   {sum(r[2] not in (None, r[0]) for r in rows)}")
    print(f"time, ms: middle {statistics.median(times):.0f}, slowest {max(times):.0f}, {len(times)} sentences")
    if a.show:
        for wanted, text, rule, found in rows:
            if (rule or (found.kind if found else "none")) != wanted:
                print(f"  {wanted}: {text!r} -> rule {rule}, offer {found.question if found else None}")
            elif found:
                print(f"  ok {text!r} -> {found.question} -> {found.words}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
