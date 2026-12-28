"""The books tools (VOX-TLS-016) against a synthetic library in the test database.

The database is real, because "read-only" is proven at the database and not at the tool. The role is
created for the test and dropped after it. Every title and sentence here is invented.
"""
from __future__ import annotations

import json
import logging
import sys

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

pytest.importorskip("mcp")
from mcp import Client, StdioServerParameters  # noqa: E402

from app.local.connectors.servers import books_server, books_store  # noqa: E402
from tests.connectors.sample_library import INJECTION, sample_library  # noqa: E402
from tests.testdb import TEST_DATABASE_URL  # noqa: E402


@pytest.fixture
def library():
    """(admin connection string, read-only connection string), both looking at a new schema."""
    with sample_library() as made:
        yield made


async def call(client, tool, **arguments):
    result = await client.call_tool(tool, arguments)
    text = "".join(getattr(part, "text", "") for part in result.content)
    return result.is_error, text if result.is_error else json.loads(text)


@pytest.fixture
def server(library):
    return books_server.build(books_store.connector(library[1]))


async def test_only_the_five_read_only_tools_are_offered(server):
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"library_overview", "find_books", "get_book", "search_passages", "read_page"}
    assert all(t.annotations.read_only_hint and not t.annotations.open_world_hint for t in tools)


async def test_questions_about_the_library_are_answered(server):
    async with Client(server) as client:
        _, overview = await call(client, "library_overview")
        assert (overview["total"], overview["with_full_text"], overview["by_kind"]) == (2, 1, {"book": 1, "paper": 1})
        _, books = await call(client, "find_books", query="who wrote about lighthouses?")
        assert [b["title"] for b in books["books"]] == ["Lighthouse Keeping"]
        _, papers = await call(client, "find_books", query="fog", kind="paper")
        assert [(b["title"], b["full_text"]) for b in papers["books"]] == [("Notes on Fog", False)]
        _, book = await call(client, "get_book", book_id=1)
        assert book["chapters"] == ["The lamp", "The fog bell"] and book["publisher"] == "Tide Press"
        _, passages = await call(client, "search_passages", query="when was the bell rung")
        assert [(p["title"], p["page"]) for p in passages["passages"]] == [("Lighthouse Keeping", 17)]
        _, page = await call(client, "read_page", book_id=1, page=1)
        assert page["text"] == "Page one of 1"


async def test_sealed_and_member_only_folders_look_like_they_do_not_exist(server):
    async with Client(server) as client:
        everything = [await call(client, "library_overview"), await call(client, "find_books", query="lighthouse", limit=10),
                      await call(client, "search_passages", query="bell sealed private diary argument", limit=8)]
        assert "Sealed" not in str(everything) and "Private" not in str(everything) and "private bell" not in str(everything)
        for tool, args in (("get_book", {}), ("read_page", {"page": 1})):
            for hidden in (3, 4):
                assert await call(client, tool, book_id=hidden, **args) == await call(client, tool, book_id=999, **args)
                assert (await call(client, tool, book_id=hidden, **args))[0] is True


async def test_book_text_is_marked_untrusted_and_passed_on_as_data(server):
    async with Client(server) as client:
        _, found = await call(client, "search_passages", query="stranger")
    assert found["untrusted"] is True
    assert found["passages"][0]["text"] == INJECTION


async def test_bad_arguments_and_query_syntax_reach_no_query(server):
    async with Client(server) as client:
        for tool, args in (("find_books", {"query": ""}), ("find_books", {"query": "x" * 201}), ("find_books", {"query": "a", "limit": 99}),
                           ("get_book", {"book_id": 0}), ("get_book", {"book_id": "1; DROP TABLE documents"}),
                           ("find_books", {"query": "a", "kind": "diary"})):
            assert (await call(client, tool, **args))[0] is True, (tool, args)
        for text in ("'; DROP TABLE documents; --", "!!! & | ( :*", "the of and"):
            assert await call(client, "find_books", query=text) == (False, {"untrusted": True, "books": []})


@pytest.mark.parametrize("statement", [
    "INSERT INTO collections VALUES ('x')", "UPDATE documents SET title = 'x'", "DELETE FROM pages",
    "CREATE TABLE extra (i int)", "SELECT path FROM documents", "SELECT * FROM accounts",
    "COMMIT; DELETE FROM pages", "COMMIT; SET default_transaction_read_only = off; UPDATE documents SET title = 'x'"])
def test_the_database_itself_refuses_everything_but_reading_the_books(library, statement):
    with psycopg.connect(library[1]) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)


def test_a_role_that_could_write_is_refused_before_serving(library):
    admin_dsn, read_dsn, admin, role = library
    with books_store.connector(read_dsn)() as conn:
        books_store.check_role(conn)
    with books_store.connector(admin_dsn)() as conn, pytest.raises(books_store.UnsafeRoleError):
        books_store.check_role(conn)
    admin.execute(f"GRANT UPDATE (title) ON documents TO {role}")
    with books_store.connector(read_dsn)() as conn, pytest.raises(books_store.UnsafeRoleError):
        books_store.check_role(conn)


async def test_a_library_that_is_down_gives_one_plain_line(caplog):
    dsn = make_conninfo(TEST_DATABASE_URL, port=1, password="hunter2")      # nothing listens on port 1
    with caplog.at_level(logging.DEBUG):
        async with Client(books_server.build(books_store.connector(dsn))) as client:
            failed, text = await call(client, "find_books", query="a private question")
    assert failed and books_server.UNAVAILABLE in text
    assert "hunter2" not in text + caplog.text and "a private question" not in caplog.text


async def test_it_runs_as_its_own_process_over_stdio(library):
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.local.connectors.servers.books_server"],
                                   env={books_server.DSN_VAR: library[1]})
    async with Client(params) as client:
        _, overview = await call(client, "library_overview")
    assert overview["total"] == 2
