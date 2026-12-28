"""Named, read-only queries over a Bookhound library (VOX-TLS-016).

There is no way to pass SQL in. Every query is written here, takes typed values as bound parameters
and is bounded by a row limit, a text limit and the role's own statement time limit.

Two things keep it read-only and private, and neither depends on a model:

- the database role. `check_role` refuses to serve with a role that could write anything, so a
  settings mistake (Bookhound's own role, a superuser) stops the server instead of widening it;
- `_VISIBLE`, in every query. A Bookhound folder can be sealed from AI or limited to some members.
  The assistant is not a member, so it sees only folders that allow AI and have no member list. A
  book in any other folder is reported exactly like one that does not exist.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import psycopg
from psycopg.rows import dict_row

MAX_QUERY_CHARS = 200
MAX_BOOKS = 10
MAX_PASSAGES = 8
MAX_PASSAGE_CHARS = 1200
MAX_PAGE_CHARS = 4000
MAX_SUMMARY_CHARS = 600
MAX_OUTLINE_ITEMS = 40
MAX_LABEL_CHARS = 200
CONNECT_TIMEOUT_S = 3
STATEMENT_TIMEOUT_MS = 5000

_VISIBLE = "d.collection IN (SELECT name FROM collections WHERE ai_enabled AND members = '{}')"
_BOOK = "d.id, d.title, d.authors, d.year, d.doc_type, d.topics, d.page_count, (d.stage = 'ready') AS full_text"

# A question asked aloud rarely has every word in the text, so any word may match and the rank puts
# the passages with the most of them first. plainto_tsquery drops punctuation and operators, so the
# text cannot carry query syntax.
_ANY_WORD = "(SELECT replace(plainto_tsquery('english', %(q)s)::text, '&', '|')::tsquery AS tq) q"


class UnsafeRoleError(RuntimeError):
    """The database role could write. The message names the reason, never the connection."""


def connector(dsn: str) -> Callable[[], AbstractContextManager[psycopg.Connection]]:
    """One short read-only connection per call: nothing is held open against Bookhound's database."""
    def connect() -> psycopg.Connection:
        conn = psycopg.connect(dsn, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_S,
                               application_name="voxscribe-books")
        conn.read_only = True
        conn.execute("SELECT set_config('statement_timeout', %s, false)", (str(STATEMENT_TIMEOUT_MS),))
        return conn
    return connect


def check_role(conn: psycopg.Connection) -> None:
    """Raise UnsafeRoleError unless this role can only read."""
    role = conn.execute("SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles "
                        "WHERE rolname = current_user").fetchone()
    if role is None or any(role.values()):
        raise UnsafeRoleError("the books role has administrator rights")
    writable = conn.execute(
        """SELECT count(*) AS n FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
           WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND s.nspname !~ '^pg_' AND s.nspname <> 'information_schema'
             AND (pg_has_role(c.relowner, 'USAGE')
                  OR has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE, TRIGGER')
                  OR has_any_column_privilege(c.oid, 'INSERT, UPDATE'))""").fetchone()["n"]
    if writable:
        raise UnsafeRoleError("the books role can write to a table")
    if conn.execute("SELECT has_schema_privilege(current_schema(), 'CREATE') AS yes").fetchone()["yes"]:
        raise UnsafeRoleError("the books role can create tables")


def _cut(text: str | None, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + " ..."


def _book(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "book_id": row["id"],
        "title": _cut(row["title"], MAX_LABEL_CHARS),
        "authors": [_cut(a, MAX_LABEL_CHARS) for a in (row["authors"] or [])[:5]],
        "year": row["year"],
        "kind": row["doc_type"],
        "topics": [_cut(t, MAX_LABEL_CHARS) for t in (row["topics"] or [])[:8]],
        "pages": row["page_count"],
        "full_text": bool(row["full_text"]),
    }


def _outline(value: Any) -> list[str]:
    """Chapter names from the stored outline: a list of strings, or of objects with a title."""
    names = []
    for item in value if isinstance(value, list) else []:
        name = item.get("title") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip():
            names.append(_cut(name, MAX_LABEL_CHARS))
        if len(names) == MAX_OUTLINE_ITEMS:
            break
    return names


def overview(conn: psycopg.Connection) -> dict[str, Any]:
    kinds = conn.execute(f"SELECT coalesce(d.doc_type, 'unknown') AS kind, count(d.id) AS n FROM documents d "
                         f"WHERE {_VISIBLE} GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
    ready = conn.execute(f"SELECT count(d.id) AS n FROM documents d WHERE {_VISIBLE} AND d.stage = 'ready'").fetchone()
    topics = conn.execute(f"SELECT t AS topic, count(d.id) AS n FROM documents d, unnest(d.topics) t WHERE {_VISIBLE} "
                          f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 15").fetchall()
    return {"total": sum(k["n"] for k in kinds), "with_full_text": ready["n"],
            "by_kind": {k["kind"]: k["n"] for k in kinds},
            "top_topics": [{"topic": _cut(t["topic"], MAX_LABEL_CHARS), "count": t["n"]} for t in topics]}


def find_books(conn: psycopg.Connection, query: str, kind: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
    """Books whose title, author, topic or summary match any word of the query, best match first."""
    rows = conn.execute(
        f"""SELECT {_BOOK} FROM (
              SELECT d.*, setweight(to_tsvector('english', coalesce(d.title, '')), 'A')
                       || setweight(to_tsvector('english', array_to_string(d.authors, ' ')), 'A')
                       || setweight(to_tsvector('english', array_to_string(d.topics, ' ')), 'B')
                       || setweight(to_tsvector('english', coalesce(d.summary, '')), 'C') AS words
              FROM (SELECT id, title, authors, year, doc_type, topics, page_count, stage, summary, collection
                    FROM documents) d
              WHERE {_VISIBLE} AND (%(kind)s::text IS NULL OR d.doc_type = %(kind)s)) d,
            {_ANY_WORD}
            WHERE d.words @@ q.tq ORDER BY ts_rank_cd(d.words, q.tq) DESC, d.id LIMIT %(n)s""",
        {"q": query, "kind": kind, "n": min(limit, MAX_BOOKS)}).fetchall()
    return [_book(r) for r in rows]


def get_book(conn: psycopg.Connection, book_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_BOOK}, d.publisher, d.summary, d.outline FROM documents d "
                       f"WHERE d.id = %s AND {_VISIBLE}", (book_id,)).fetchone()
    if row is None:
        return None
    return _book(row) | {"publisher": _cut(row["publisher"], MAX_LABEL_CHARS) or None,
                         "summary": _cut(row["summary"], MAX_SUMMARY_CHARS) or None,
                         "chapters": _outline(row["outline"])}


def search_passages(conn: psycopg.Connection, query: str, book_id: int | None = None,
                    limit: int = 5) -> list[dict[str, Any]]:
    """Passages from books whose full text is ready, best match first, each with its page."""
    rows = conn.execute(
        f"""SELECT d.id, d.title, c.page_no, c.section, c.text
            FROM chunks c JOIN documents d ON d.id = c.document_id, {_ANY_WORD}
            WHERE {_VISIBLE} AND d.stage = 'ready' AND c.fts @@ q.tq AND (%(book)s::bigint IS NULL OR d.id = %(book)s)
            ORDER BY ts_rank_cd(c.fts, q.tq, 1) DESC, c.id LIMIT %(n)s""",
        {"q": query, "book": book_id, "n": min(limit, MAX_PASSAGES)}).fetchall()
    return [{"book_id": r["id"], "title": _cut(r["title"], MAX_LABEL_CHARS), "page": r["page_no"],
             "section": _cut(r["section"], MAX_LABEL_CHARS) or None, "text": _cut(r["text"], MAX_PASSAGE_CHARS)}
            for r in rows]


def read_page(conn: psycopg.Connection, book_id: int, page: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT d.id, d.title, p.page_no, p.text FROM pages p JOIN documents d ON d.id = p.document_id "
                       f"WHERE p.document_id = %s AND p.page_no = %s AND {_VISIBLE}", (book_id, page)).fetchone()
    if row is None:
        return None
    return {"book_id": row["id"], "title": _cut(row["title"], MAX_LABEL_CHARS), "page": row["page_no"],
            "text": _cut(row["text"], MAX_PAGE_CHARS)}
