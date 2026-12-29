"""The shape of the engine's code: no new tangle between its areas, and no new giant file.

An area is a folder of app/local. Two areas that import each other cannot be understood, tested or
moved alone. Both lists below hold what existed on 2026-12-28 and only get shorter: an entry is never
added or raised to make a change pass.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "app" / "local"

TANGLED = {
    ("agents", "tools"),
    ("agents", "turns"),
    ("chief_of_staff", "memory_store"),
    ("chief_of_staff", "routers"),
    ("connectors", "tools"),
    ("tools", "voice"),
    ("turns", "voice"),
}

MAX_LINES = 800
LARGER = {
    "voice/host.py": 2859,
    "voice/spoken_time.py": 1806,
    "models.py": 853,
    "audio_engine.py": 842,
    "store_meetings.py": 820,
}


def imported(source: str) -> set[str]:
    """The areas of app.local that this source names in an import, wherever in the file it stands."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return {name.split(".")[2] for name in names if name.startswith("app.local.")}


def both_ways(links: set[tuple[str, str]]) -> set[tuple[str, str]]:
    return {(a, b) for a, b in links if a < b and (b, a) in links}


def test_no_two_more_areas_import_each_other():
    areas = {p.name for p in LOCAL.iterdir() if (p / "__init__.py").exists()}
    links = {(area, other) for area in areas for file in (LOCAL / area).rglob("*.py")
             for other in imported(file.read_text(encoding="utf-8")) & areas if other != area}
    found = both_ways(links)
    assert found - TANGLED == set(), "these areas now import each other: move what they share into one of them"
    assert TANGLED - found == set(), "untangled: take these pairs out of TANGLED"


def test_no_file_grows_past_its_limit():
    lines = {p.relative_to(LOCAL).as_posix(): len(p.read_text(encoding="utf-8").splitlines())
             for p in LOCAL.rglob("*.py")}
    over = {name: count for name, count in lines.items() if count > LARGER.get(name, MAX_LINES)}
    assert over == {}, "split these files by what they do"


@pytest.mark.parametrize("source, areas", [
    ("from app.local.voice.host import VoiceHost", {"voice"}),
    ("from app.local import voice, tools", {"voice", "tools"}),
    ("import app.local.turns.router", {"turns"}),
    ("def f():\n    from app.local.agents import records", {"agents"}),
    ("from app.localish.voice import x\nimport json", set()),
])
def test_an_import_is_seen_however_it_is_written(source, areas):
    assert imported(source) == areas


def test_a_link_counts_only_when_it_goes_both_ways():
    assert both_ways({("a", "b"), ("b", "a"), ("a", "c")}) == {("a", "b")}
