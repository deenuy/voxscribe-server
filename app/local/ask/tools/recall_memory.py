"""What the person asked VoxScribe to remember, or confirmed. What it drew by itself and nobody confirmed is not evidence."""
from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage, through_the_runtime
from app.local.memory_store.service import embedded_question
from app.local.memory_store.store import MemoryStore
from app.local.tools import builtin
from app.local.tools.runtime import ToolResult

LEAST = 0.5                 # how near in meaning an item has to be when it shares no word


async def run(c: Call, look: Look) -> Found:
    query, store = c.query or look.question, MemoryStore.for_app(look.app)

    async def read(_args: dict) -> ToolResult:
        found = await store.stated(await store.lexemes(query), **await embedded_question(look.app, query), least=LEAST, limit=look.limit)
        return ToolResult(fields={"count": len(found)}, items=tuple(found))
    outcome = await through_the_runtime(look, builtin.MEMORY_RECALL, {"about": query[:200]}, read)
    return [place(i) for i in outcome.items], f"{len(outcome.items)} remembered items"


def place(item) -> dict:
    return passage("memory", TOOL.source, item.id, f"Remembered on {own.day(item.created_at)}", f"The person asked to remember: {item.content}", itemId=item.id, toolId=TOOL.source)


async def again(look: Look, ref: dict) -> str:
    rows = await own.rows(look, "SELECT content FROM memory_items WHERE id = %s AND deleted_at IS NULL", (ref["itemId"],))
    return rows[0][0] if rows else ""


TOOL = Tool("recall_memory", "look up what the person asked VoxScribe to remember: facts about them, preferences, people", run, "memory", "Looking at what you asked me to remember",
            (builtin.MEMORY_RECALL,))
