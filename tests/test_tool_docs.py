"""Every tool has a runbook page in docs/tools/, with the same headings, and the index lists it."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.local.connectors.catalog import CONNECTORS
from app.local.tools.builtin import TOOLS, tool_key
from app.local.tools.registry import default_registry

DOCS = Path(__file__).resolve().parent.parent / "docs" / "tools"
HEADINGS = ["What it does", "How it works", "Files", "Inputs, outputs and limits",
            "Permissions and what leaves the machine", "Settings and secrets", "Run it alone", "Test it",
            "What goes wrong and how to tell", "Change or remove it"]
PAGES = sorted(p for p in DOCS.glob("*.md") if p.name != "README.md")


def problems(records: list[str], connectors: dict[str, tuple[list[str], tuple[str, ...]]],
             docs: Path = DOCS) -> list[str]:
    """What is missing, for these records and {connector: (its records, its variables)}."""
    found, pages = [], {p.stem: p.read_text() for p in docs.glob("*.md") if p.name != "README.md"}
    index = (docs / "README.md").read_text().partition("## Index")[2]
    for record in records:
        tool = TOOLS[tool_key(record)].id
        if tool not in pages:
            found.append(f"{record}: no page docs/tools/{tool}.md")
        elif f"`{record}`" not in pages[tool]:
            found.append(f"{tool}.md does not name the record {record}")
    for connector, (served, variables) in connectors.items():
        page = pages.get(TOOLS[tool_key(served[0])].id, "")
        found += [f"connector {connector}: its page does not name `{word}`"
                  for word in (connector, *variables) if f"`{word}`" not in page]
    for name, text in pages.items():
        if re.findall(r"^## (.+)$", text, re.MULTILINE) != HEADINGS:
            found.append(f"{name}.md: the headings are not the ones every page has, in their order")
        if f"({name}.md)" not in index:
            found.append(f"the index in README.md does not list {name}.md")
    return found


RECORDS = [s.name for s in default_registry().specs()]
SERVED = {c.name: ([t.name for t in c.tools], c.env) for c in CONNECTORS}


def test_every_tool_and_connector_has_a_complete_page_in_the_index():
    assert problems(RECORDS, SERVED) == []


def test_what_is_missing_is_found(tmp_path):
    for page in DOCS.glob("*.md"):
        (tmp_path / page.name).write_text(page.read_text())
    (tmp_path / "timers.md").unlink()
    weather = tmp_path / "weather.md"
    weather.write_text(weather.read_text().replace("## Test it", "## Tests"))
    readme = tmp_path / "README.md"
    readme.write_text(readme.read_text().replace("(reminders.md)", "(elsewhere.md)"))
    found = " ".join(problems([*RECORDS, "web.fetch"], {**SERVED, "new": (["books.find"], ("A_KEY",))}, tmp_path))
    for expected in ("no page docs/tools/timers.md", "web.fetch", "connector new", "A_KEY", "weather.md: the headings",
                     "does not list reminders.md"):
        assert expected in found


@pytest.mark.parametrize("page", [*PAGES, DOCS / "README.md"], ids=lambda p: p.name)
def test_a_page_names_files_that_exist_and_links_that_work(page):
    text = page.read_text()
    root = DOCS.parent.parent
    for path in re.findall(r"\b((?:app|tests|docs)/[\w/]+\.(?:py|md))\b", text):
        assert (root / path).is_file(), path
    for link in re.findall(r"\]\(([\w.]+\.md)\)", text):
        assert (DOCS / link).is_file(), link
    assert "—" not in text
