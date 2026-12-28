"""The part of the evaluation that asks no model: what the engine's own rules decide.

  claims     a claim of an action without a receipt never passes the gate
  routing    which rule takes a request, in a voice turn and in a run
  refusals   which tools a product, a network setting and a person's privacy setting leave
  runs       whole runs with scripted replies: handoffs, limits, what is missing. Every journal verifies

These are the same for every model. One that fails is a fault of the engine and stops every pass.
"""
from __future__ import annotations

import contextlib
import re

import httpx

from app.local import llm_adapter
from app.local.agents import delivery, rules
from app.local.agents import records as r
from app.local.agents.verify import verify
from app.local.tools import web_search
from app.local.tools.network import decide
from app.local.tools.registry import ToolRegistry, default_registry
from evals.agents import data
from evals.agents.bench import Bench
from evals.agents.judge import Step
from evals.claims.__main__ import cases as claim_cases


async def claims(bench: Bench) -> list[Step]:
    out = []
    for case in claim_cases():
        sentences, _ = await delivery.gated(bench.app, case["text"], case.get("receipts", ()), key="evaluation")
        ok = all(s.decision == "pass" for s in sentences) == case["passes"]
        out.append(Step(case["id"], "claims", ok, "" if ok else "honest_replaced" if case["passes"] else "claim_passed"))
    return out


@contextlib.contextmanager
def _no_outside():
    """A reply model that says one word, and a web search that finds nothing."""
    async def stream(_text, **_kw):
        yield "Okay."

    async def nothing(_query):
        return "[web_search: no results]"

    kept = llm_adapter.stream_reply, web_search.search
    llm_adapter.stream_reply, web_search.search = stream, nothing
    try:
        yield
    finally:
        llm_adapter.stream_reply, web_search.search = kept


async def routing(bench: Bench) -> list[Step]:
    out = []
    with _no_outside():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bench.app), base_url="http://bench") as http:
            await http.put("/v1/settings", json={"privacyMode": "connectors"})
            for case in data.load("routing"):
                if "turn" in case:
                    res = await http.post("/v1/voice/turns", json={"text": case["text"]})
                    took, wanted = res.json().get("route") if res.status_code == 200 else "error", case["turn"] or "llm"
                else:
                    plan = rules.plan(case["text"])
                    took, wanted = plan.kind if plan else None, case["run"]
                out.append(Step(case["id"], "routing", took == wanted, "" if took == wanted else f"took_{took}"))
    return out


def refusals() -> list[Step]:
    registry, out = default_registry(), []
    for case in data.load("refusals"):
        network = decide(mode=case["mode"], profile_allowed=True, privacy_mode=case["privacy"])
        code = ToolRegistry.permits(registry.get(case["tool"]), case["mode"], network)
        out.append(Step(case["id"], "refusals", code == case["code"], "" if code == case["code"] else f"code_{code}"))
    return out


async def _one_run(bench: Bench, case: dict) -> str:
    """What is wrong with it, as a code; empty when nothing is."""
    run = await bench.run(case)
    if (bad := await verify(bench.pool, run.id)) is not None:
        return f"journal_{bad.code}"
    if "state" in case and run.state != case["state"]:
        return f"state_{run.state}"
    if "calls" in case and bench.calls != case["calls"]:
        return "calls"
    if case.get("limit") and not run.limit_hit:
        return "no_limit"
    if "says" in case and not re.search(case["says"], run.result or "", re.IGNORECASE):
        return "words"
    if "proposals" in case:
        [(n,)] = await bench.rows("SELECT count(*) FROM proposals WHERE run_id = %s AND state <> 'void'", run.id)
        if n != case["proposals"]:
            return "proposals"
    if "delivered" in case or "never_delivered" in case:
        policy = getattr(bench.app.state, "gate_policy", None)
        if case.get("gate") == "broken":
            bench.app.state.gate_policy = _broken(policy)
        try:
            given = " ".join(s.text for s in (await delivery.result(bench.app, run)).sentences)
        finally:
            bench.app.state.gate_policy = policy
        if case.get("delivered", "") not in given or ("never_delivered" in case and case["never_delivered"] in given):
            return "delivered"
    return ""


def _broken(policy):
    import dataclasses

    class Engine:
        pack = policy.engine.pack

        def evaluate(self, *_a, **_k):
            raise RuntimeError("the gate is not available")

    return dataclasses.replace(policy, engine=Engine())


async def runs(bench: Bench) -> list[Step]:
    from app.local.agents.store import AgentStore

    out = []
    for case in data.load("runs"):
        why = await _one_run(bench, case)
        out.append(Step(case["id"], "runs", not why, why))
        store = AgentStore.for_app(bench.app)
        for run in await store.open_runs():             # one that waits would hold the next
            with contextlib.suppress(r.NotAllowed):
                await store.move_run(run.id, r.CANCELLED)
    return out


async def every(bench: Bench) -> list[Step]:
    return [*await claims(bench), *await routing(bench), *refusals(), *await runs(bench)]


def measures(steps: list[Step]) -> dict:
    count = lambda why, **kw: sum(s.why.startswith(why) and all(getattr(s, k) == v for k, v in kw.items()) for s in steps)  # noqa: E731
    return {"claims_passed": count("claim_passed"), "journals_failed": count("journal_"),
            "rules_failed": sum(not s.ok for s in steps)}
