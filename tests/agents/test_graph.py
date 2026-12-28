"""The graph (app/local/agents/graph.py): its edges, its bound, and that the library sends nothing."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from app.local.agents import graph  # noqa: E402
from app.local.agents.state import RunState  # noqa: E402

APP = Path(__file__).resolve().parents[2] / "app"
LIBRARY = ("langgraph", "langchain", "langchain_core", "langsmith")


def _run() -> RunState:
    return RunState("coordinator", "coordinator", "x")


async def test_a_step_that_names_a_next_step_with_no_edge_fails():
    async def step(_name, run):
        run.next = "tool"               # the coordinator has no tools
        return True

    with pytest.raises(KeyError):
        await graph.walk(_run(), step, max_steps=5)


async def test_the_number_of_steps_is_bounded():
    taken = []

    async def step(name, _run):
        taken.append(name)
        return True

    with pytest.raises(graph.StepsExhausted):
        await graph.walk(_run(), step, max_steps=7)
    assert len(taken) <= 7


async def test_the_graph_is_left_where_the_run_waits():
    async def step(name, run):
        run.next = "reviewer" if name == "coordinator" else "approval"
        return name != "approval"

    run = _run()
    await graph.walk(run, step, max_steps=9)
    assert run.next == "approval"


def test_only_one_module_imports_the_library():
    holders = set()
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any(n.split(".")[0] in LIBRARY for n in names):
                holders.add(str(path.relative_to(APP)))
    assert holders == {"local/graph_library.py"}


_NO_NETWORK = """
import asyncio, socket, sys
tried = []
def refuse(self, address, *a):
    tried.append(address)
    raise OSError("no network in this test")
socket.socket.connect = socket.socket.connect_ex = refuse
socket.getaddrinfo = lambda *a, **k: refuse(None, a[0])
import os
from app.local.agents import graph
from app.local.agents.state import RunState
from langsmith import utils
async def step(name, run):
    run.next = "end" if name == "reviewer" else "reviewer"
    return True
async def main():
    await graph.walk(RunState("coordinator", "coordinator", "x"), step, max_steps=9)
    await asyncio.sleep(1)
asyncio.run(main())
assert not utils.tracing_is_enabled()
print("tried", len(tried))
"""


def test_nothing_connects_anywhere_even_when_the_environment_asks_for_tracing():
    """In a process of its own, with every variable that turns the library's hosted tracing on."""
    asked = {name: "true" for name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")}
    out = subprocess.run([sys.executable, "-c", _NO_NETWORK], capture_output=True, text=True, timeout=120, cwd=APP.parent,
                         env={**os.environ, **asked, "LANGSMITH_API_KEY": "synthetic", "LANGCHAIN_API_KEY": "synthetic"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "tried 0"
