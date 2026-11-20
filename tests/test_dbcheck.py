"""The automatic data-access validator: extract a file's SQL and check it read-only against a DB.

The load-bearing proofs: SQL is extracted from a Python file whether in ``.execute(...)`` or assigned
to a name; a read query that is schema-grounded passes; a write is flagged as a read-only violation;
a hallucinated column or missing table hard-fails with the DB's own error; and the database is only
ever read (the check cannot change data).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from evalloop.grade.dbcheck import check_file, extract_queries, find_sqlite


def _db(tmp: Path) -> Path:
    path = tmp / "app.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE users(id INTEGER, name TEXT, country TEXT)")
    conn.executemany("INSERT INTO users VALUES (?,?,?)", [(1, "ada", "US"), (2, "bob", "GB")])
    conn.commit()
    conn.close()
    return path


_SRC = """
GET_US = "SELECT id, name FROM users WHERE country = 'US'"
def fetch_us(conn): return conn.execute(GET_US).fetchall()
def bad_col(conn): return conn.execute("SELECT id, nope FROM users").fetchall()
def bad_tbl(conn): return conn.execute("SELECT * FROM orders").fetchall()
def wipes(conn): conn.execute("DELETE FROM users WHERE id = 1")
"""


def test_extracts_sql_from_execute_and_assignment() -> None:
    qs = extract_queries(_SRC)
    assert any(q.startswith("SELECT id, name") for q in qs)   # assigned to a name
    assert any("DELETE" in q for q in qs)                      # inline in .execute(...)
    assert len(qs) == 4


def test_find_sqlite(tmp_path: Path) -> None:
    db = _db(tmp_path)
    assert find_sqlite(tmp_path) == db
    assert find_sqlite(tmp_path / "nope") is None


def test_the_layers_pass_read_fail_write_and_fail_bad_schema(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "repo.py").write_text(_SRC)
    by_cat = {c.category: c for c in check_file(tmp_path / "repo.py", db)}
    assert by_cat["shape"].verdict == "passed" and "1 row" in by_cat["shape"].detail
    assert by_cat["read_only"].verdict == "failed" and "DELETE" in by_cat["read_only"].detail
    # both the bad column and the missing table are schema failures (last one wins the dict key)
    schema_fails = [c for c in check_file(tmp_path / "repo.py", db) if c.category == "schema"]
    assert {c.verdict for c in schema_fails} == {"failed"}
    assert any("no such column" in c.detail for c in schema_fails)
    assert any("no such table" in c.detail for c in schema_fails)


def test_the_database_is_never_written(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "repo.py").write_text(_SRC)
    check_file(tmp_path / "repo.py", db)   # includes a DELETE query
    conn = sqlite3.connect(db)
    remaining = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()
    assert remaining == 2, "the DELETE must never have run — validation is read-only"


def test_a_file_without_sql_yields_nothing(tmp_path: Path) -> None:
    (tmp_path / "plain.py").write_text("def add(a, b):\n    return a + b\n")
    assert check_file(tmp_path / "plain.py", _db(tmp_path)) == []


# -- SQL kept in .env, read by the code from the environment --------------------------------------

_ENV_APP = (
    "import os\nfrom sqlalchemy import text\n\n"
    "def load(conn):\n"
    "    return conn.execute(text(os.getenv('SQL_QUERY', '')))\n"
    "URL = os.environ['DATABASE_URL']\n"
)


def test_names_read_from_the_environment_are_found() -> None:
    from evalloop.grade.dbcheck import env_names

    src = "import os\nfrom os import getenv, environ\na = os.getenv('A')\nb = environ.get('B')\nc = os.environ['C']\nd = getenv('A')\n"
    assert env_names(src) == ["A", "B", "C"]


def test_a_query_in_dotenv_is_checked_and_labelled_with_its_variable(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "app.py").write_text(_ENV_APP, encoding="utf-8")
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgres://user:hunter2@host/db\nexport SQL_QUERY=\"SELECT id, name FROM users\"\n",
        encoding="utf-8",
    )
    cases = check_file(tmp_path / "app.py", db, root=tmp_path)
    assert [(c.verdict, c.category) for c in cases] == [("passed", "shape")]
    assert cases[0].name.startswith("SQL_QUERY in .env:")
    assert all("hunter2" not in f"{c.name} {c.detail} {c.query}" for c in cases)  # the URL is never kept


def test_a_hallucinated_column_in_dotenv_fails_schema(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "app.py").write_text(_ENV_APP, encoding="utf-8")
    (tmp_path / ".env.example").write_text("SQL_QUERY=SELECT nope FROM users\n", encoding="utf-8")
    (case,) = check_file(tmp_path / "app.py", db, root=tmp_path)
    assert case.verdict == "failed" and case.category == "schema"


def test_without_a_root_the_env_is_not_consulted(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "app.py").write_text(_ENV_APP, encoding="utf-8")
    (tmp_path / ".env").write_text("SQL_QUERY=SELECT id FROM users\n", encoding="utf-8")
    assert check_file(tmp_path / "app.py", db) == []


# -- the original result: a query whose answer changes is flagged --------------------------------

from evalloop.grade.dbcheck import check_sql_file  # noqa: E402
from evalloop.grade.sql_baseline import SqlBaselines  # noqa: E402


def test_a_sql_file_is_checked_and_its_original_result_is_remembered(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sql = tmp_path / "sample_query.sql"
    sql.write_text("-- users by id\nSELECT id, name FROM users ORDER BY id;\n", encoding="utf-8")
    results = SqlBaselines(tmp_path)
    (first,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert first.verdict == "passed" and "recorded 2 row(s) as the original result" in first.detail
    assert first.name.startswith("sample_query.sql: SELECT id, name")
    (again,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert again.verdict == "passed" and "same 2 row(s)" in again.detail

    sql.write_text("SELECT id, name FROM users WHERE country = 'US' ORDER BY id;\n", encoding="utf-8")
    (changed,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert changed.verdict == "failed" and changed.category == "result_changed"
    assert "the query changed" in changed.detail and "returned 1 row(s), the original result had 2" in changed.detail
    assert "missing 1, first (2, bob)" in changed.detail

    assert results.accept() == 1  # "accept results": the new answer becomes the original
    (accepted,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert accepted.verdict == "passed" and "recorded 1 row(s)" in accepted.detail


def test_changed_data_is_named_as_the_cause(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sql = tmp_path / "q.sql"
    sql.write_text("SELECT id FROM users", encoding="utf-8")
    results = SqlBaselines(tmp_path)
    check_sql_file(sql, db, root=tmp_path, baselines=results)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO users VALUES (3, 'cy', 'FR')")
    conn.commit()
    conn.close()
    (case,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert case.verdict == "failed" and "the data changed" in case.detail and "unexpected 1, first (3)" in case.detail


def test_a_seed_script_is_not_a_query_file(tmp_path: Path) -> None:
    db = _db(tmp_path)
    seed = tmp_path / "seed.sql"
    seed.write_text("CREATE TABLE t (id INT);\nINSERT INTO t VALUES (1);\n", encoding="utf-8")
    assert check_sql_file(seed, db, root=tmp_path, baselines=SqlBaselines(tmp_path)) == []


def test_the_env_query_is_compared_with_its_original_result_too(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (tmp_path / "app.py").write_text(_ENV_APP, encoding="utf-8")
    (tmp_path / ".env").write_text("SQL_QUERY=SELECT id FROM users\n", encoding="utf-8")
    results = SqlBaselines(tmp_path)
    check_file(tmp_path / "app.py", db, root=tmp_path, baselines=results)
    (tmp_path / ".env").write_text("SQL_QUERY=SELECT id FROM users WHERE id > 1\n", encoding="utf-8")
    (case,) = check_file(tmp_path / "app.py", db, root=tmp_path, baselines=results)
    assert case.verdict == "failed" and "the query changed" in case.detail
    assert results.keys() == ["app.py:SQL_QUERY"]
    assert (tmp_path / ".evalloop" / ".gitignore").exists()


def test_a_blob_result_is_the_same_on_the_next_unchanged_run(tmp_path: Path) -> None:
    # A BLOB kept as plain hex ("0001") read back as the number 1 and never matched the live bytes.
    db = tmp_path / "b.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE files(id INTEGER, body BLOB)")
    conn.executemany("INSERT INTO files VALUES (?,?)", [(1, b"\x00\x01"), (2, b"\x10")])
    conn.commit()
    conn.close()
    sql = tmp_path / "q.sql"
    sql.write_text("SELECT id, body FROM files ORDER BY id", encoding="utf-8")
    results = SqlBaselines(tmp_path)
    check_sql_file(sql, db, root=tmp_path, baselines=results)
    (again,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert again.verdict == "passed", again.detail
    conn = sqlite3.connect(db)
    conn.execute("UPDATE files SET body = x'0002' WHERE id = 1")
    conn.commit()
    conn.close()
    (changed,) = check_sql_file(sql, db, root=tmp_path, baselines=results)
    assert changed.verdict == "failed" and "first (1, 0001)" in changed.detail and "first (1, 0002)" in changed.detail


# -- `evalloop sql check|accept`: the same check, once, from the command line ---------------------


def test_the_sql_command_checks_records_flags_and_accepts(tmp_path: Path, capsys: "pytest.CaptureFixture[str]") -> None:
    from evalloop.__main__ import main

    _db(tmp_path)
    (tmp_path / "app.py").write_text(_ENV_APP, encoding="utf-8")
    (tmp_path / ".env").write_text("DATABASE_URL=postgres://u:hunter2@h/db\nSQL_QUERY=SELECT id FROM users\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_x(c):\n    c.execute('DELETE FROM users')\n", encoding="utf-8")
    assert main(["sql", "check", str(tmp_path)]) == 0
    first = capsys.readouterr().out
    assert "recorded 2 row(s)" in first and "1 query checked, 0 with a problem" in first
    assert "tests/test_app.py" not in first and "hunter2" not in first  # a test's DELETE is not the app's

    (tmp_path / ".env").write_text("SQL_QUERY=SELECT id FROM users WHERE id > 1\n", encoding="utf-8")
    assert main(["sql", "check", str(tmp_path)]) == 1
    assert "the query changed" in capsys.readouterr().out
    assert main(["sql", "accept", str(tmp_path)]) == 0
    assert "1 original result replaced" in capsys.readouterr().out
    assert main(["sql", "check", str(tmp_path)]) == 0
    assert main(["sql", "accept", str(tmp_path), "no-such-query"]) == 1


def test_the_sql_command_without_a_database_decides_nothing(tmp_path: Path) -> None:
    from evalloop.__main__ import main

    (tmp_path / "app.py").write_text("q = 'SELECT 1'\n", encoding="utf-8")
    assert main(["sql", "check", str(tmp_path)]) == 2
