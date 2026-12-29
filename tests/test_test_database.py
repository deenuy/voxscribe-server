"""The suite cannot reach live data: one test database, never the engine's own, refused when its public schema is used.

The incident behind this: a boot test started an engine on the default database, which migrated the developer's live
public schema with two unmerged migrations. Tests now run on a dedicated database (tests/testdb.py) and a session
guard refuses the run when that database is the engine's, or when its public schema holds rows.
"""

import ast
from pathlib import Path

import pytest

from app.local.config import Config
from tests import testdb

TESTS = Path(__file__).parent


def test_the_test_database_is_not_the_engine_default_database():
    assert not testdb.same_database(testdb.TEST_DATABASE_URL, Config().database_url)
    assert testdb.DEFAULT_TEST_DATABASE_URL.endswith("/voxscribe_dev")


def test_no_test_file_names_a_database_of_its_own():
    """Every test reaches Postgres through tests/testdb.py; a literal database URL elsewhere is a second definition."""
    allowed = {"testdb.py", "test_test_database.py", "test_config.py"}  # test_config checks the engine's default
    offenders = []
    for path in TESTS.rglob("*.py"):
        if path.name in allowed or "room" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("postgresql://"):
                if "localhost:59999" in node.value:  # the unreachable server the degraded-health test points at
                    continue
                offenders.append(f"{path.relative_to(TESTS)}:{node.lineno}")
    assert not offenders, f"database URL defined outside tests/testdb.py: {offenders}"


@pytest.mark.parametrize("a,b,same", [
    ("postgresql://localhost:5432/engine_db", "postgresql://127.0.0.1/engine_db", True),
    ("postgresql://localhost/engine_db", "postgresql:///engine_db?host=/tmp", True),
    ("postgresql://me:secret@localhost:5432/engine_db", "postgresql://localhost/engine_db", True),
    ("postgresql://localhost/engine_db", "postgresql://localhost/other_db", False),
    ("postgresql://localhost:5433/engine_db", "postgresql://localhost:5432/engine_db", False),
    ("postgresql://db.internal/engine_db", "postgresql://localhost/engine_db", False),
    ("postgresql://localhost/engine_db?options=-c%20search_path%3Ddev,public", "postgresql://localhost/engine_db", False),
])
def test_same_database_compares_name_server_and_port(a, b, same):
    assert testdb.same_database(a, b) is same


def test_the_guard_refuses_the_engine_default_database_without_connecting(tmp_path):
    def must_not_connect(*_a, **_k):
        raise AssertionError("the guard connected to the engine's database")

    reason = testdb.unsafe_reason(Config().database_url, repo_root=tmp_path, connect=must_not_connect)
    assert reason and "engine's own database" in reason and "default Config" in reason


def test_the_guard_refuses_the_database_a_repo_env_file_names(tmp_path):
    (tmp_path / ".env").write_text("VOXSCRIBE_DATABASE_URL=postgresql://owner:hunter2@localhost:5432/someones_live_db\n")
    reason = testdb.unsafe_reason("postgresql://localhost/someones_live_db", repo_root=tmp_path,
                                  connect=lambda *a, **k: pytest.fail("connected"))
    assert reason and ".env" in reason
    assert "hunter2" not in reason and "owner" not in reason  # no credential in the message


def test_the_guard_reads_the_main_checkout_env_file_from_a_linked_worktree(tmp_path):
    main, wt = tmp_path / "main", tmp_path / "wt"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n")
    (main / ".env").write_text("VOXSCRIBE_DATABASE_URL=postgresql://localhost/main_checkout_db\n")
    reason = testdb.unsafe_reason("postgresql://localhost/main_checkout_db", repo_root=wt,
                                  connect=lambda *a, **k: pytest.fail("connected"))
    assert reason and str(main / ".env") in reason


class _Public:
    """A connection to a database whose public schema has these tables: name -> does it hold a row. No database is made for it."""

    def __init__(self, tables: dict[str, bool]) -> None:
        self._tables, self._found = tables, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, *_):
        self._found = [(n,) for n in sorted(self._tables)] if "pg_tables" in sql else [(self._tables[sql.split('public."')[1].split('"')[0]],)]
        return self

    def fetchall(self):
        return self._found

    def fetchone(self):
        return self._found[0]


@pytest.mark.parametrize(("tables", "refused"), [({}, False), ({"meetings": False}, False), ({"meetings": True}, True)])
def test_the_guard_refuses_a_test_database_whose_public_schema_holds_rows(tmp_path, tables, refused):
    """A database whose public schema holds rows is in use by something other than the suite."""
    reason = testdb.unsafe_reason("postgresql://localhost/some_db", repo_root=tmp_path, connect=lambda *_a, **_k: _Public(tables))
    assert (reason is not None) is refused and (not refused or "meetings" in reason and "public schema" in reason)


def test_the_live_database_is_never_a_test_database(tmp_path):
    live = "postgresql://localhost/voxscribe"
    assert "live database" in testdb.unsafe_reason(live, repo_root=tmp_path, connect=lambda *_a, **_k: pytest.fail("connected"))
    for step in (testdb.create, testdb.drop):
        with pytest.raises(SystemExit, match="live database"):
            step(live)


def test_the_guard_lets_an_unreachable_test_database_through(tmp_path):
    """Unit tests run without Postgres; the database tests then fail on their own."""
    assert testdb.unsafe_reason("postgresql://localhost:59999/nowhere", repo_root=tmp_path) is None


def test_the_suite_database_is_safe_right_now():
    assert testdb.unsafe_reason() is None


def test_schema_url_keeps_an_existing_query_string():
    assert testdb.schema_url("t_x", "postgresql://localhost/db").endswith("/db?options=-c%20search_path%3Dt_x,public")
    assert testdb.schema_url("t_x", "postgresql://localhost/db?sslmode=disable").endswith(
        "?sslmode=disable&options=-c%20search_path%3Dt_x,public")


def test_creating_the_test_database_refuses_the_engine_database():
    with pytest.raises(SystemExit, match="engine's own database"):
        testdb.create(Config().database_url)
