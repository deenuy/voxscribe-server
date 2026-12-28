"""Ideas, their PRDs, and projects."""
from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage

_SQL = """
    SELECT * FROM (
        SELECT 'idea' AS kind, i.id, i.title, concat_ws(E'\\n', i.summary, 'Status: ' || i.status, 'Project: ' || p.name) AS body, i.updated_at AS at
        FROM ideas i LEFT JOIN projects p ON p.id = i.project_id
        UNION ALL
        SELECT 'prd', i.id, i.title, d.markdown, d.generated_at FROM idea_prds d JOIN ideas i ON i.id = d.idea_id WHERE d.markdown IS NOT NULL
        UNION ALL
        SELECT 'project', id, name, description, updated_at FROM projects WHERE coalesce(description, '') <> ''
    ) w, websearch_to_tsquery('english', %s) q
    WHERE to_tsvector('english', w.title || ' ' || w.body) @@ q
    ORDER BY ts_rank_cd(to_tsvector('english', w.title || ' ' || w.body), q) DESC, w.at DESC NULLS LAST LIMIT %s"""
_NAME = {"idea": "Idea", "prd": "PRD", "project": "Project"}


async def run(c: Call, look: Look) -> Found:
    query = c.query or look.question
    found = []
    for kind, key, title, body, *_ in await own.rows(look, _SQL, (own.any_word(query), look.limit * 2)):
        text = own.window(body or "", query)
        if text and own.fits(query, f"{title} {text}"):
            found.append(passage(kind, TOOL.source, key, title, text, section=_NAME[kind],
                                 **({"projectId": key} if kind == "project" else {"ideaId": key})))
    return found[:look.limit], f"{len(found[:look.limit])} ideas, PRDs and projects"


TOOL = Tool("search_ideas", "find the person's ideas, PRDs and projects", run, "ideas", "Searching your ideas and projects")
