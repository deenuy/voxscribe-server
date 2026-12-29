"""Take everything an engine kept without sign-in into the account of the person it belongs to (VOX-PLT-017).

Without sign-in all of it is in one shared schema. With sign-in each person works in a schema of their own and the shared
one is seen by nobody. This copies every table of the shared schema into the schema of one account: conversations,
memory, reminders, commitments, runs, settings, the profile and what comes later, because it reads the tables from the
database and not from a list here.

    uv run python scripts/adopt_history.py --database-url <url> --subject <the account's id> --dry-run
    uv run python scripts/adopt_history.py --database-url <url> --subject <the account's id>

  - Stop the engine first, and make a backup.
  - It copies. The shared rows stay until you remove them, so nothing is lost when something goes wrong.
  - It refuses an account that has a history already: two histories are not mixed.
  - All or nothing: one transaction. It compares the number of rows of every table before it commits.
  - With --data-dir it also copies the files the engine keeps (app/local/kept_files.py). Without it their sources are
    there and the files are not, so they cannot be read again.
  - Stored passwords and keys are locked to the place they were saved in, so they are not copied: enter them again.

To undo: DROP SCHEMA <name> CASCADE, with the name it prints.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

import psycopg
from psycopg import sql

sys.path.insert(0, os.getcwd())
from app.local import tenancy  # noqa: E402
from app.local.kept_files import tenant_files_dir  # noqa: E402
from app.local.migrations import run_migrations  # noqa: E402

SHARED = "public"
LEFT_OUT = {"schema_migrations", "meta",
            "connector_secrets"}        # encrypted for the shared place; they do not open anywhere else
# What says that a person has used an account already.
_USED = ("meetings", "memory_items", "reminders", "agent_runs", "commitments")


async def tables(conn, schema: str) -> set[str]:
    rows = await (await conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'", (schema,))).fetchall()
    return {r[0] for r in rows} - LEFT_OUT


async def in_order(conn, schema: str, names: set[str]) -> list[str]:
    """Parents before children, from the foreign keys the database knows."""
    rows = await (await conn.execute(
        "SELECT c.relname, p.relname FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid JOIN pg_class p ON p.oid = k.confrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE k.contype = 'f' AND n.nspname = %s AND c.oid <> p.oid", (schema,))).fetchall()
    needs = {name: {p for c, p in rows if c == name and p in names} for name in names}
    out: list[str] = []
    while needs:
        ready = sorted(name for name, parents in needs.items() if parents <= set(out))
        if not ready:
            raise SystemExit(f"these tables need each other: {sorted(needs)}")
        out += ready
        needs = {k: v for k, v in needs.items() if k not in ready}
    return out


async def columns(conn, schema: str, table: str) -> dict[str, tuple[bool, bool]]:
    """name -> (it fills itself in from other columns, it numbers itself)"""
    rows = await (await conn.execute(
        "SELECT column_name, is_generated = 'ALWAYS', is_identity = 'YES' FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (schema, table))).fetchall()
    return {name: (generated, identity) for name, generated, identity in rows}


async def count(conn, schema: str, table: str) -> int:
    return (await (await conn.execute(sql.SQL("SELECT count(*) FROM {}.{}").format(
        sql.Identifier(schema), sql.Identifier(table)))).fetchone())[0]


async def copy_table(conn, shared: str, key: str, table: str) -> int:
    here, there = await columns(conn, shared, table), await columns(conn, key, table)
    names = [c for c in there if c in here and not there[c][0]]
    picked = [sql.SQL("{}").format(sql.Literal(key)) if c == "tenant" else sql.Identifier(c) for c in names]
    await conn.execute(sql.SQL("INSERT INTO {}.{} ({}) OVERRIDING SYSTEM VALUE SELECT {} FROM {}.{}").format(
        sql.Identifier(key), sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, names)), sql.SQL(", ").join(picked),
        sql.Identifier(shared), sql.Identifier(table)))
    for name in (c for c in names if there[c][1]):
        await conn.execute(sql.SQL("SELECT setval(pg_get_serial_sequence(%s, %s), GREATEST((SELECT max({}) FROM {}.{}), 1))").format(
            sql.Identifier(name), sql.Identifier(key), sql.Identifier(table)), (f'"{key}"."{table}"', name))
    return await count(conn, key, table)


async def adopt(database_url: str, subject: str, *, provider: str = "google", dry_run: bool = False,
                shared: str = SHARED) -> dict[str, int]:
    """table -> rows copied. SystemExit with the reason when it does not go on; nothing is changed then."""
    key = tenancy.tenant_key(subject)
    async with await psycopg.AsyncConnection.connect(database_url) as conn:
        names = await in_order(conn, shared, await tables(conn, shared))
        found = {name: await count(conn, shared, name) for name in names}
    if dry_run:
        return found
    async with await psycopg.AsyncConnection.connect(database_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(key)))
    await run_migrations(database_url, schema=key)
    async with await psycopg.AsyncConnection.connect(database_url) as conn, conn.transaction():
        await conn.execute(sql.SQL("SET LOCAL search_path TO {}, public").format(sql.Identifier(key)))
        there = await tables(conn, key)
        missing = [n for n in names if n not in there and found[n]]
        if missing:
            raise SystemExit(f"this version of the engine does not know these tables: {missing}")
        if used := [n for n in _USED if n in there and await count(conn, key, n)]:
            raise SystemExit(f"this account has a history already ({', '.join(used)}): two histories are not mixed")
        for name in [n for n in reversed(names) if n in there]:         # defaults that a first sign-in wrote
            if await count(conn, key, name):
                await conn.execute(sql.SQL("DELETE FROM {}.{}").format(sql.Identifier(key), sql.Identifier(name)))
        copied = {name: await copy_table(conn, shared, key, name) for name in names if name in there}
        if wrong := [n for n in copied if copied[n] != found[n]]:
            raise SystemExit(f"the number of rows does not agree for {wrong}: nothing was changed")
        await conn.execute("UPDATE user_profile SET subject = %s, provider = %s", (subject, provider))
    return copied


def copy_files(data_dir: Path, subject: str) -> int:
    """How many files were copied beside the rows. What the account has already stays as it is."""
    shared, own = tenant_files_dir(data_dir, None), tenant_files_dir(data_dir, tenancy.tenant_key(subject))
    if not shared.is_dir():
        return 0
    shutil.copytree(shared, own, dirs_exist_ok=True)
    return sum(f.is_file() for f in shared.rglob("*"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--subject", required=True, help="the account's id: the `sub` of its token")
    parser.add_argument("--provider", default="google", choices=("google", "password"))
    parser.add_argument("--data-dir", type=Path, help="the engine's data folder, to copy its files too")
    parser.add_argument("--dry-run", action="store_true", help="only say what would be copied")
    args = parser.parse_args()
    done = asyncio.run(adopt(args.database_url, args.subject, provider=args.provider, dry_run=args.dry_run))
    if args.data_dir and not args.dry_run:
        print(f"  {'files':<28}{copy_files(args.data_dir, args.subject)}")
    for name, rows in done.items():
        if rows:
            print(f"  {name:<28}{rows}")
    print(f"schema {tenancy.tenant_key(args.subject)}: {sum(done.values())} rows in {len(done)} tables"
          f"{' would be copied; nothing was changed' if args.dry_run else ' copied. The shared ones are still there.'}")


if __name__ == "__main__":
    main()
