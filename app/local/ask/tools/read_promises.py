"""What the person promised and what they are waiting for. A promise found in a recording and not accepted is not one yet."""
from app.local.ask.lists import iso, listed, when
from app.local.ask.tools.base import Call, Found, Look, Tool, through_the_runtime
from app.local.chief_of_staff.commitments import I_OWE, OWED_TO_ME, Commitments
from app.local.tools import builtin
from app.local.tools.runtime import ToolResult

_SAID = {(I_OWE,): {"some": "You have {count} to keep.", "none": "You have no open promises."},
         (OWED_TO_ME,): {"some": "You are waiting for {count}.", "none": "You are waiting for nothing that is written down."},
         (I_OWE, OWED_TO_ME): {"some": "There are {count} open, yours and others'.", "none": "You have no open promises, and you are waiting for none."}}


async def _read(look: Look, ways: tuple[str, ...] = (I_OWE, OWED_TO_ME)) -> dict:
    async def read(args: dict) -> ToolResult:
        found = await Commitments.for_app(look.app).in_force(args["direction"])
        return ToolResult(fields={"said": "", "count": len(found)}, items=tuple(found))
    items = [i for way in ways for i in (await through_the_runtime(look, builtin.COMMITMENT_LIST, {"direction": way}, read)).items]
    tz = look.now.tzinfo
    both = {I_OWE: "Promised by the person: ", OWED_TO_ME: "The person waits for this: "} if len(ways) > 1 else {}
    lines = [f"{both.get(i.direction, '')}{i.what}{f', {i.person}' if i.person else ''}"
             f"{f', due {when(i.due_on, tz)}' if i.due_on else ''}" for i in items]
    place = listed("promises", TOOL.source, "Open promises", lines, ("promise", "promises"),
                   **_SAID[ways], toolId=TOOL.source, ways=list(ways),
                   items=[{"id": i.id, "title": i.what, "due": iso(i.due_on, tz), "note": ", ".join(filter(None, ("they owe you" if i.direction == OWED_TO_ME else "", i.person)))} for i in items])
    mine = sum(i.direction == I_OWE for i in items)
    return place | {"counts": sorted({*place["counts"], mine, len(items) - mine})}


async def run(c: Call, look: Look) -> Found:
    place = await _read(look, *([(c.query,)] if c.query in (I_OWE, OWED_TO_ME) else []))
    return [place], place["text"].splitlines()[0]


async def again(look: Look, ref: dict) -> str:
    return (await _read(look, tuple(ref.get("ways", (I_OWE, OWED_TO_ME)))))["full"]


TOOL = Tool("read_promises", "read what the person promised to others and what others owe them", run, "commitments", "Looking at your promises", (builtin.COMMITMENT_LIST,))
