# Book library

## What it does

Answers from the person's own books in a Bookhound library: how many there are, finding one, its details,
passages about something, and one page. It can only read. Personal only.

## How it works

A tool server runs five queries that are written in its code. There is no way to pass a query in. Search is by
words, not by meaning: any word may match, and the best match comes first.

Two things keep it safe, and neither depends on a model:

- The database role. The server refuses to start with a role that could write, create or administer anything.
- One condition in every query. A folder that is sealed from AI, or limited to some members, is never visible.
  A book in one is reported exactly like a book that does not exist.

## Files

- `app/local/connectors/servers/books_server.py`: the five tools and their errors
- `app/local/connectors/servers/books_store.py`: the queries, the bounds and the check of the role
- `app/local/tools/builtin.py`: the records `books.overview`, `books.find`, `books.details`, `books.passages`
  and `books.page`
- `app/local/connectors/catalog.py`: the connector `books`
- `tests/connectors/sample_library.py`: a made-up library to try it on

## Inputs, outputs and limits

- `books.overview`: nothing in.
- `books.find`: `query`, at most 200 characters; optional `kind`; optional `limit`, at most 10.
- `books.details`: `book_id`.
- `books.passages`: `query`; optional `book_id`; optional `limit`, at most 8.
- `books.page`: `book_id` and `page`.
- Out: `text`, the answer as JSON cut to 20,000 characters, and `result_count`.
- Time limit: 15 s, with 3 s to connect and 5 s for a query.

## Permissions and what leaves the machine

It needs a PostgreSQL role made for it, with `CONNECT` on the library's database, `USAGE` on its schema, and
`SELECT` on `collections`, `pages`, `chunks`, and the columns of `documents` that the queries name. Never use the
library's own role. `sample_library.py` creates such a role and shows the grants.

The only connection is to the library's database. Everything read is private and untrusted: it goes to the role
that asked, and never to a log or an audit row, which keep digests.

## Settings and secrets

- `VOXSCRIBE_BOOKS_DATABASE_URL`: the address of the library's database, with the read-only role. It is a secret,
  because it holds the role's password. It is given only to this server's process.

## Run it alone

On a made-up library, created in the test database and dropped afterwards. The user of that database must be
allowed to create a role:

```bash
make test-db
uv run --extra dev python -m tests.connectors.sample_library books.find '{"query": "lighthouse"}'
```

On a real library, set the variable and use the probe with the same arguments. It prints what it finds.

## Test it

```bash
uv run --extra dev pytest tests/connectors/test_books_server.py tests/connectors/test_catalog.py -q
```

## What goes wrong and how to tell

- `not_configured`: the variable is not set.
- `unsafe_role`: the role could write something, or is an administrator. Fix the grants, not the check.
- `unreachable`: the database does not answer, or refuses the role. The connector is degraded, its tools leave
  the shortlist, and it is tried again by itself.
- `not_found`: no such book or page, or it is in a folder that is not visible.
- `too_slow`: the query passed its limit. A more specific question helps.
- Nothing found for a book that is there: `full_text` is false until Bookhound has read it, so only its title,
  author, topics and summary can match.

## Change or remove it

A new query goes into `books_store.py` with the visibility condition, a row limit and a text limit, then a tool in
`books_server.py`, a record, and its digest in `catalog.py`. Add a test that a hidden folder stays hidden. To
remove it, delete the records, the `books` line in `TOOLS`, the connector, the two files, their tests and this
page; then drop the database role.
