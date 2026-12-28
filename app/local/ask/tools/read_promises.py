"""What the person promised and what they are waiting for. A promise found in a recording and not accepted is not one yet."""
from app.local.ask.lists import listed, when
from app.local.ask.tools.base import Call, Found, Look, Tool, through_the_runtime
from app.local.chief_of_staff.commitments import I_OWE, OWED_TO_ME, Commitments
from app.local.tools import builtin
from app.local.tools.runtime import ToolResult


async def _read(look: Look) -> dict:
    async def read(args: dict) -> ToolResult:
        found = await Commitments.for_app(look.app).in_force(args["direction"])
        return ToolResult(fields={"said": "", "count": len(found)}, items=tuple(found))
    items = [i for way in (I_OWE, OWED_TO_ME) for i in (await through_the_runtime(look, builtin.COMMITMENT_LIST, {"direction": way}, read)).items]
    tz = look.now.tzinfo
    lines = [f"{'Promised by the person' if i.direction == I_OWE else 'The person waits for this'}: {i.what}{f', {i.person}' if i.person else ''}"
             f"{f', due {when(i.due_on, tz)}' if i.due_on else ''}" for i in items]
    place = listed("promises", TOOL.source, "Open promises", lines, ("promise", "promises"), toolId=TOOL.source)
    mine = sum(i.direction == I_OWE for i in items)
    return place | {"counts": sorted({*place["counts"], mine, len(items) - mine})}


async def run(_c: Call, look: Look) -> Found:
    place = await _read(look)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, _ref: dict) -> str:
    return (await _read(look))["text"]


TOOL = Tool("read_promises", "read what the person promised to others and what others owe them", run, "commitments", "Looking at your promises", (builtin.COMMITMENT_LIST,))
