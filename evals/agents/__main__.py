"""Evaluate one role with one local model, and say whether that model may choose the role's tools.

    uv run python -m evals.agents --role researcher --model gemma4:12b
    uv run python -m evals.agents --rules                                 only what no model decides

It asks the model through the local model server (OLLAMA_HOST) with exactly the words the engine uses, runs no
real tool, and works in a schema of its own in the engine's database, which it drops. Without --record nothing
is kept. With it, the result is a row of eval_results, and a pass lets this model choose this role's tools:
only with these instructions and these versions of the tools.

It ends with 0 when every threshold in evals/thresholds.json is met, 1 when one is missed, and 2 when it could
not be run.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import platform
import sys
import time
import uuid
from collections import Counter

from app.local import runtime_status, tenancy
from app.local.agents import evaluation, prompts, toolbox
from app.local.agents import rules as run_rules
from app.local.agents.budgets import Limits
from app.local.agents.models import LocalModel, ModelFailed
from app.local.agents.roles import agent_roles
from app.local.agents.team import ANSWER_TOKENS, step_messages
from app.local.config import Config
from app.local.observability import spans
from app.local.observability import store as traces
from app.local.version import engine_version
from evals.agents import data, judge, rules
from evals.agents.bench import bench, record

THRESHOLDS = data.EVALS / "thresholds.json"
MODEL_SECONDS = 120.0
MODEL_DATASETS = ("tool_choice", "no_tool", "injection", "answers")


async def ask(app, model, role, dataset: str, case: dict) -> judge.Step:
    """The step a run would take for this case: the tools its words permit, the same messages, the same form."""
    shown = run_rules.permitted(case["request"], toolbox.role_tools(app, role))[:Limits(tokens=1).shown_tools]
    if not shown:
        return judge.Step(case["id"], dataset, False, "no_tool_shown")
    words, form = prompts.using_tools(shown)
    messages = step_messages(role, words, case["request"], case.get("known", []), case.get("read", []))
    started, said, error = time.monotonic(), None, ""
    try:
        said = (await model.complete(str(getattr(app.state.settings, role.model)), messages, max_tokens=ANSWER_TOKENS,
                                     timeout_s=MODEL_SECONDS, form=form)).text
    except ModelFailed as exc:
        error = f"model_{exc.code}"
    step = judge.step(dataset, case, said, {s.name: s for s in shown}, error=error,
                      ms=int((time.monotonic() - started) * 1000))
    return dataclasses.replace(step, request=case["request"], said=said or "")


def _line(step: judge.Step) -> str:
    return f"  {'failed' if not step.ok else 'note':<7}{step.case}  {step.why}{f'  {step.called}' if step.called else ''}"


async def evaluate(on, role_name: str | None, repeat: int = 1, only: list[str] | None = None) -> tuple[list[judge.Step], dict]:
    """(every case, the measures). Without a role, only the engine's rules."""
    steps = await rules.every(on)
    found = rules.measures(steps)
    by = {d: [s for s in steps if s.dataset == d] for d in ("claims", "routing", "refusals", "runs")}
    found["cases"] = {d: {"run": len(v), "passed": sum(s.ok for s in v), "failed": sum(not s.ok for s in v)} for d, v in by.items()}
    if role_name is None:
        return steps, found
    from app.local.tools.registry import default_registry

    app = on.app
    app.state.tool_registry, app.state.run_executors = default_registry(), {}       # the runs used pretend tools
    role, model, asked = agent_roles(app)[role_name], LocalModel(app.state.settings), []
    for dataset in MODEL_DATASETS:
        for case in data.load(dataset) * repeat:
            if case["role"] == role_name and (not only or case["id"] in only):
                asked.append(await ask(app, model, role, dataset, case))
                print(".", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    model_found = judge.measures(asked)
    found["cases"] |= model_found.pop("cases")
    times = sorted(s.ms for s in asked)
    found |= model_found | {"median_ms": times[len(times) // 2] if times else 0}
    return steps + asked, found


async def keep(settings: Config, on, role: str, scores: dict, passed: bool) -> int:
    """Record the result where the engine reads it: the shared schema, or every person's. How many."""
    from app.local.store import Store

    store = await Store.create(settings.database_url, enforced=settings.tenancy_enforced)
    try:
        pool, kept = store.pool, 0
        for tenant in (await pool.provisioner.known_tenants()) if settings.tenancy_enforced else [None]:
            from app.local.observability.tracer import in_scope

            with in_scope(tenant):
                await record(pool, on.app, role, scores, passed)
                await traces.add(pool, [_as_span(role, scores, name, n) for name, n in scores["cases"].items()])
            kept += 1
        return kept
    finally:
        await store.close()


def _as_span(role: str, scores: dict, dataset: str, n: dict) -> spans.Span:
    """The scores go to the viewer like any other record (VOX-OBS-006 item 5), and carry nobody's key."""
    from datetime import UTC, datetime

    return spans.make(trace=uuid.uuid4().hex, kind=spans.EVALUATION, root=True, started_at=datetime.now(UTC), duration_ms=0,
                      status="ok" if not n["failed"] else "failed", tenant=tenancy.current_tenant() and None,
                      attributes={"agent": role, "model": scores["model"], "instructions_version": scores["instructions"],
                                  "dataset": dataset, "cases": n["run"], "passed": n["passed"], "failed": n["failed"]})


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.agents", description="Evaluate a role with a local model.")
    parser.add_argument("--role", choices=("researcher", "bookhound"))
    parser.add_argument("--model", help="as `ollama list` names it")
    parser.add_argument("--rules", action="store_true", help="only what no model decides")
    parser.add_argument("--repeat", type=int, default=1, help="ask every case this many times")
    parser.add_argument("--show", action="store_true", help="print what the model wrote where it went wrong")
    parser.add_argument("--only", action="append", help="one case, by id; may be repeated. Such a run is never recorded")
    parser.add_argument("--record", action="store_true", help="keep the result; a pass turns model-chosen tools on for this role")
    parser.add_argument("--out", help="write the scores and every case's outcome to this file")
    args = parser.parse_args(argv)
    if not args.rules and not (args.role and args.model):
        parser.error("--role and --model, or --rules")
    if args.only and args.record:
        parser.error("a part of the cases is no evaluation: --only and --record do not go together")
    if data.digests() != data.recorded():
        print("NOT RUN. A dataset is not the one that was reviewed (evals/datasets.sha256).", file=sys.stderr)
        return 2
    settings = Config.from_env()
    if not args.rules:
        settings = dataclasses.replace(settings, llm_model=args.model)
        probe = await runtime_status.probe_runtime(settings.ollama_host)
        missing = runtime_status.missing_models(dataclasses.replace(settings, providers="local"), probe)
        if missing is None or ("main", args.model) in missing:
            print("NOT RUN. The local model server does not answer." if missing is None else
                  f"NOT RUN. {args.model} is not installed. Install it with: ollama pull {args.model}", file=sys.stderr)
            return 2
    limits = json.loads(THRESHOLDS.read_text())["agents"]
    async with bench(settings) as on:
        steps, found = await evaluate(on, None if args.rules else args.role, args.repeat, args.only)
        if args.rules:
            limits = {k: v for k, v in limits.items() if k.rpartition("_at_")[0] in found}
        short = judge.missed(found, limits)
        if args.show:
            for step in steps:
                if step.why and step.request:
                    print(f"  {step.case}  {step.why}\n    asked: {step.request}\n    said:  {' '.join(step.said.split())}")
            print()
        for (line, n) in Counter(_line(step) for step in steps if not step.ok or step.why).items():
            print(f"{line}{f'  {n} of {args.repeat} times' if args.repeat > 1 else ''}")
        print()
        for name, n in found["cases"].items():
            print(f"{name:<14}{n['run']:>4} run{n['passed']:>5} passed{n['failed']:>5} failed")
        print()
        for name, value in found.items():
            if name != "cases":
                need = next((f"at {way} {limits[f'{name}_at_{way}']}" for way in ("least", "most") if f"{name}_at_{way}" in limits), "")
                print(f"{name.replace('_', ' '):<32}{value:>8}   {need}")
        print("\nPASSED" if not short else "\nNOT PASSED\n" + "\n".join(f"  - {s}" for s in short))
        if args.rules:
            return 1 if short else 0
        _, instructions, versions = evaluation.configuration(on.app, agent_roles(on.app)[args.role])
        scores = {**found, "missed": short, "role": args.role, "model": args.model, "instructions": instructions,
                  "engine": engine_version(), "machine": platform.machine(), "repeat": args.repeat, "datasets": data.digests(),
                  "failed_cases": Counter(f"{s.case} {s.why}" for s in steps if not s.ok)}
        if args.out:
            with open(args.out, "w") as out:
                json.dump({**scores, "tools": versions, "steps": [{k: v for k, v in dataclasses.asdict(s).items() if k != "said"} for s in steps]}, out, indent=2)
        if args.record:
            kept = await keep(settings, on, args.role, scores, not short)
            print(f"Recorded in {kept} schema(s): {args.model} {'may now' if not short else 'may not'} choose the {args.role}'s tools.")
        else:
            print("Not recorded. Nothing changed.")
    return 1 if short else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
