"""What this person asked before. A hint, never a source, so a mistake is not used again as evidence. In a project only
what was asked in it, and outside only what was asked outside: an answer can hold what a project remembers.

Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py); here it reads the engine's own table.
"""
import re

from app.local.ask.tools.base import Call, Found, Look, Tool


async def run(c: Call, look: Look) -> Found:
    words = " OR ".join(re.findall(r"[^\W_]{3,}", c.query)) or c.query or look.question
    async with look.pool.connection() as conn:
        past = await (await conn.execute(
            "SELECT r.question, r.answer, r.created_at::date FROM ask_runs r, websearch_to_tsquery('english', %s) tq"
            " WHERE (r.checks->>'answered')::boolean AND coalesce(r.good, true) AND NOT r.left_out AND NOT r.answer_left_out"
            " AND to_tsvector('english', r.question || ' ' || r.answer) @@ tq"
            " AND r.project_id IS NOT DISTINCT FROM %s"
            " ORDER BY ts_rank_cd(to_tsvector('english', r.question || ' ' || r.answer), tq) DESC, r.created_at DESC LIMIT 3", (words, look.project.id if look.project else None))).fetchall()
    return [], "\n".join(f"{day} asked: {question} Answer began: {answer[:300]}" for question, answer, day in past) or "Nothing asked before on this"


TOOL = Tool("recall_answers", "look up what this person asked here before and what was answered. Use when they refer to an earlier question",
            run, "earlier_questions", "Looking at earlier questions", alone=True)
