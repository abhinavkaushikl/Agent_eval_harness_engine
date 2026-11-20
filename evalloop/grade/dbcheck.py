"""Automatic, no-oracle validation of a data-access file's SQL against a read-only snapshot.

When you save a ``.py`` that talks to a database, EvalLoop does **not** run your Python (hard to do
safely) and does **not** need a spec. It extracts the SQL your file issues and runs the layers that
need nothing from you, through the EL-305 read-only envelope against a SQLite snapshot:

* **read-only safety** — a data-fetch path must only READ; an ``INSERT``/``UPDATE``/``DELETE``/DDL is
  flagged (and the envelope would reject it before the wire anyway);
* **schema grounding** — the query references real tables/columns (a hallucinated one hard-fails with
  the database's own error);
* **executes** — the statement actually runs (no syntax error);
* **shape** — how many rows come back.

The SQL can also live outside the code: the file looks up ``SQL_QUERY`` in the environment and the
query sits in the project's ``.env``. For every constant name the file looks up (a ``getenv`` call,
an ``environ.get`` call or an ``environ`` subscript), the value of that name in ``.env`` (else ``.env.example``)
is checked too, **only when that value is a SQL statement**. Every other line, including a
``DATABASE_URL`` with its password, is skipped as it is read: never kept, stored, shown or logged.
The process environment itself is never read.

A standalone ``.sql`` file that holds one read-only query (``sample_query.sql``) is checked the same
way; a script with writes in it (a seed or migration) is not a data-fetch path and is left alone.

**Did the result change?** With ``baselines`` (:mod:`evalloop.grade.sql_baseline`), each query's
rows are compared with the original result recorded the first time it ran, keyed by where the query
lives, so an edit that silently changes the answer (4 rows to 1) fails with what changed.

Correctness — are the rows *right* — is deliberately NOT here: nothing can know your intended result
for free, so that stays an opt-in reference query (the ``sql`` eval spec). This module only reads,
through a read-only connection, so it can never change your data.
"""

from __future__ import annotations

import ast
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from evalloop.connect.envelope import StatementKind, classify_statements
from evalloop.grade.sql_baseline import SqlBaselines
from evalloop.grade.sql_execution import Snapshot, has_order_by

__all__ = ["DbCase", "ENV_FILES", "check_sql_file", "env_names", "env_queries", "env_value", "extract_queries", "check_file", "find_sqlite", "SQL_LEADERS"]

#: Where a project keeps settings, in the order they are consulted: the real one, then the template.
ENV_FILES = (".env", ".env.example")

SQL_LEADERS = ("select", "with", "insert", "update", "delete", "create", "drop", "alter", "replace", "truncate")
_LEADS = re.compile(r"^\s*(" + "|".join(SQL_LEADERS) + r")\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DbCase:
    """One extracted query and how it fared on the no-oracle layers."""

    name: str        # a short label (the query, flattened and truncated)
    verdict: str     # "passed" | "failed"
    detail: str
    category: str    # read_only | schema | executes | shape
    query: str


def extract_queries(source: str) -> list[str]:
    """Every SQL string literal in a Python file — whether in ``.execute(...)`` or assigned to a name.

    Pure AST: a string constant whose first keyword is SQL is treated as a query. A non-parseable
    file yields nothing (never executed).
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _LEADS.match(node.value):
            q = node.value.strip()
            if q not in seen:
                seen.add(q)
                out.append(q)
    return out


def env_names(source: str) -> list[str]:
    """The constant names a file looks up in the environment: a ``getenv`` call, an ``environ.get``
    call or an ``environ`` subscript. Pure AST (the file is parsed, never run), in first-seen order."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    found: list[str] = []

    def is_environ(node: ast.expr) -> bool:
        return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
            isinstance(node, ast.Name) and node.id == "environ")

    for node in ast.walk(tree):
        key: ast.expr | None = None
        if isinstance(node, ast.Call) and node.args:
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "getenv") or (isinstance(func, ast.Name) and func.id == "getenv"):
                key = node.args[0]
            elif isinstance(func, ast.Attribute) and func.attr == "get" and is_environ(func.value):
                key = node.args[0]
        elif isinstance(node, ast.Subscript) and is_environ(node.value):
            key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value not in found:
            found.append(key.value)
    return found


def env_queries(source: str, root: str | os.PathLike[str]) -> list[tuple[str, str, str]]:
    """``(name, env file, query)`` for each environment variable the file reads whose value in the
    project's ``.env`` (else ``.env.example``) is a SQL statement. Non-SQL values are never kept."""
    return _env_lookup(set(env_names(source)), root)


def _env_lookup(wanted: set[str], root: str | os.PathLike[str]) -> list[tuple[str, str, str]]:
    """``(name, env file, query)`` for each of ``wanted`` set to a SQL statement in the env files."""
    if not wanted:
        return []
    out: list[tuple[str, str, str]] = []
    for env_file in ENV_FILES:
        path = Path(root) / env_file
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("export "):
                stripped = stripped[len("export "):].lstrip()
            name, sep, value = stripped.partition("=")
            name = name.strip()
            if not sep or name not in wanted or stripped.startswith("#"):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if _LEADS.match(value):
                out.append((name, env_file, value.strip()))
                wanted.discard(name)
            # anything else (a URL, a password) is dropped here, unexamined
    return out


def env_value(root: str | os.PathLike[str], name: str) -> str | None:
    """The SQL query ``name`` is set to in the project's ``.env`` (else ``.env.example``), or None.

    Same rule as :func:`env_queries`: a value that is not a SQL statement is never returned or kept.
    """
    found = _env_lookup({name}, root)
    return found[0][2] if found else None


def _label(query: str) -> str:
    flat = " ".join(query.split())
    return flat[:52] + ("…" if len(flat) > 52 else "")


def find_sqlite(root: str | os.PathLike[str]) -> Path | None:
    """The first SQLite database file under ``root`` (``*.db`` / ``*.sqlite`` / ``*.sqlite3``)."""
    base = Path(root)
    for pattern in ("*.db", "*.sqlite", "*.sqlite3"):
        for path in sorted(base.rglob(pattern)):
            if path.is_file() and ".evalloop" not in path.parts:
                return path
    return None


def check_file(
    py_path: str | os.PathLike[str],
    db_path: str | os.PathLike[str],
    root: str | os.PathLike[str] | None = None,
    baselines: SqlBaselines | None = None,
) -> list[DbCase]:
    """Run the no-oracle layers on every query in ``py_path`` against the read-only ``db_path``.

    With ``root`` (the project), queries the file reads from the project's ``.env`` are checked too,
    labelled with the variable they came from. With ``baselines`` as well, each query's rows are
    compared with its original result.
    """
    try:
        source = Path(py_path).read_text(encoding="utf-8")
    except OSError:
        return []
    rel = _rel(py_path, root)
    items: list[tuple[str, str, str]] = []  # (baseline key, label, query)
    for n, query in enumerate(extract_queries(source), start=1):
        items.append((f"{rel}#sql{n}", _label(query), query))
    if root is not None:
        literal = {q for _, _, q in items}
        for name, env_file, query in env_queries(source, root):
            if query not in literal:
                items.append((f"{rel}:{name}", f"{name} in {env_file}: {_label(query)}", query))
    return _check(items, db_path, baselines if root is not None else None)


def check_sql_file(
    sql_path: str | os.PathLike[str],
    db_path: str | os.PathLike[str],
    root: str | os.PathLike[str] | None = None,
    baselines: SqlBaselines | None = None,
) -> list[DbCase]:
    """Check a ``.sql`` file holding one read-only query. A script with writes (a seed) yields nothing."""
    try:
        text = Path(sql_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    query = text.strip().rstrip(";").strip()
    statements = classify_statements(query) if query else []
    if len(statements) != 1 or statements[0].kind != StatementKind.READ:
        return []
    rel = _rel(sql_path, root)
    return _check([(rel, f"{PurePosixPath(rel).name}: {_label(_body(query))}", query)], db_path, baselines)


def _rel(path: str | os.PathLike[str], root: str | os.PathLike[str] | None) -> str:
    if root is None:
        return Path(path).name
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).name


def _body(query: str) -> str:
    """The query without its leading ``--`` comment lines, for a readable label."""
    lines = [ln for ln in query.splitlines() if not ln.strip().startswith("--")]
    return "\n".join(lines).strip() or query


def _check(items: list[tuple[str, str, str]], db_path: str | os.PathLike[str], baselines: SqlBaselines | None) -> list[DbCase]:
    if not items:
        return []
    snapshot = Snapshot(Path(db_path))  # read-only (mode=ro, query_only) via the envelope + connector
    cases: list[DbCase] = []
    try:
        for key, label, query in items:
            statements = classify_statements(query)
            writes = [s for s in statements if s.kind != StatementKind.READ]
            if writes:
                cases.append(DbCase(
                    label, "failed", f"issues a {writes[0].keyword} — a data-fetch path must only read",
                    "read_only", query))
                continue
            try:
                rows = snapshot.rows(query)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                category = "schema" if ("no such column" in msg or "no such table" in msg) else "executes"
                cases.append(DbCase(label, "failed", str(exc), category, query))
                continue
            except sqlite3.DatabaseError as exc:
                cases.append(DbCase(label, "failed", f"{type(exc).__name__}: {exc}", "executes", query))
                continue
            if baselines is None:
                cases.append(DbCase(
                    label, "passed", f"read-only, schema-grounded, returned {len(rows)} row(s)", "shape", query))
                continue
            verdict, detail = baselines.compare(key, query, rows, has_order_by(query))
            cases.append(DbCase(label, verdict, f"read-only, schema-grounded; {detail}",
                                "shape" if verdict == "passed" else "result_changed", query))
    finally:
        snapshot.close()
    return cases
