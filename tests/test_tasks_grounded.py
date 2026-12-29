"""A task says who and by when only if the recording does, and the end of a long recording counts as much as its beginning. Invented people."""
from __future__ import annotations

import json

import pytest

from app.local import task_service as ts


class Model:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def stream(self, system, prompt, max_tokens=0):
        self.asked.append(prompt)
        yield json.dumps({"tasks": self.replies.pop(0)})


def task(title, owner=None, due=None):
    return {"title": title, "detail": "Done when: it is there. Why: the harvest.", "owner": owner, "dueDate": due}


async def drafted(model, *lines, held_on="2026-05-04"):
    return await ts.draft_tasks(model, lines=list(lines), project=None, fake=False, held_on=held_on)


@pytest.mark.parametrize(("said", "owner", "due", "kept_owner", "kept_due"), [
    ("Mara will order the frames by Friday.", "Mara", "2026-05-08", "Mara", "2026-05-08"),
    ("Somebody will order the frames.", "Mara", "2026-05-08", None, None),
    ("We may order the frames, Mara.", "Mara Quist", "2026-05-08", "Mara Quist", None),
    ("Mara will order the frames in May.", "Mara", "2026-05-30", "Mara", "2026-05-30"),
    ("Mara will order the frames by Friday.", "Mara", "2025-05-09", "Mara", None),
    ("Mara will order the frames by Friday.", "Mara", "2031-05-09", "Mara", None)])
async def test_who_and_when_have_to_be_said(said, owner, due, kept_owner, kept_due):
    made = (await drafted(Model([task("Order the frames", owner, due)]), said))[0]
    assert (made["title"], made["owner"], made["dueDate"]) == ("Order the frames", kept_owner, kept_due)


async def test_a_long_recording_is_read_to_its_end():
    lines = ["We talk about bees and their hives all day long."] * 1500 + ["Theo will repair the roof tomorrow."]
    model = Model([task("Clean the hives"), task("Count the bees")], [task("Buy sugar")], [task("Repair the roof", "Theo", "2026-05-05")])
    made = await drafted(model, *lines)
    assert len(model.asked) == 3 and "repair the roof" in model.asked[-1]
    assert [m["title"] for m in made] == ["Clean the hives", "Buy sugar", "Repair the roof", "Count the bees"] and made[2]["owner"] == "Theo"
