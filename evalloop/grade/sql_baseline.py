"""Remember what each query in a project returned, and say when that changes.

A query that is valid, read-only and grounded in the schema can still return the wrong rows after an
edit: a new ``AND service = 'payments'`` turns 4 rows into 1, and nothing about the SQL is "broken".
Only the result says so. So the first time EvalLoop runs a project's query it records the rows as
the **original result**, keyed by *where the query lives* (``sample_query.sql``, or ``app.py`` reading
``SQL_QUERY`` from ``.env``), not by its text. Every later check compares against that record:

* the same rows: **passed**, "same N rows as the original result";
* different rows: **failed**, with what changed: how many rows, the first one missing and the first
  one new. The query *or the data* changed; the check cannot know which was intended, so it asks;
* if the new result is the right one, **accept** it (``accept results`` in the bot's chat, or
  ``evalloop sql accept <project>``) and it becomes the original.

The record lives in ``<project>/.evalloop/sql_results.json`` (that folder ignores itself in git), on
the developer's machine only. A result past ``MAX_ROWS`` is kept as a digest and a row count, so a
change is still caught, but the detail can only say that the rows differ. That cap is an
engineering limit on the file's size, not a methodology threshold.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Sequence
from pathlib import Path

from evalloop.capability.consent_store import CONSENT_DIR
from evalloop.grade.sql_execution import compare_rows

__all__ = ["MAX_ROWS", "RESULTS_FILE", "SqlBaselines"]

RESULTS_FILE = "sql_results.json"
MAX_ROWS = 1000
_IGNORE = "# EvalLoop's local state: per-machine, never committed.\n*\n"


_BLOB = "$blob"  # a BLOB cell is kept as {"$blob": hex}: plain hex text ("0001") would read back as a number


def _jsonable(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {_BLOB: bytes(value).hex()}
    return str(value)


def _restored(value: object) -> object:
    """A stored cell as the database returns it: a ``{"$blob": hex}`` back to bytes."""
    if isinstance(value, dict) and isinstance(value.get(_BLOB), str):
        try:
            return bytes.fromhex(value[_BLOB])
        except ValueError:
            return value[_BLOB]
    return value


def _digest(rows: Sequence[Sequence[object]]) -> str:
    text = json.dumps([[_jsonable(c) for c in row] for row in rows], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SqlBaselines:
    """The original result of each of a project's queries, and the comparison against it."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.path = Path(root) / CONSENT_DIR / RESULTS_FILE

    def _load(self) -> dict[str, dict[str, object]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}

    def _save(self, data: dict[str, dict[str, object]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ignore = self.path.parent / ".gitignore"
        if not ignore.exists():
            ignore.write_text(_IGNORE, encoding="utf-8")
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def keys(self) -> list[str]:
        return sorted(self._load())

    def compare(self, key: str, query: str, rows: Sequence[Sequence[object]], ordered: bool) -> tuple[str, str]:
        """``(verdict, detail)`` for ``rows`` against the original result at ``key``; records it if new."""
        data = self._load()
        known = data.get(key)
        if known is None:
            entry: dict[str, object] = {"query": query, "row_count": len(rows), "digest": _digest(rows),
                                        "recorded_at": time.time()}
            if len(rows) <= MAX_ROWS:
                entry["rows"] = [[_jsonable(c) for c in row] for row in rows]
            data[key] = entry
            self._save(data)
            return "passed", f"recorded {len(rows)} row(s) as the original result; a later change to them is flagged"
        count = known.get("row_count")
        stored = known.get("rows")
        if isinstance(stored, list):
            original = [[_restored(c) for c in r] for r in stored if isinstance(r, list)]
            same, diff = compare_rows(rows, original, ordered)
        else:
            same, diff = known.get("digest") == _digest(rows), ""
        if same:
            return "passed", f"same {len(rows)} row(s) as the original result"
        changed = "the query changed" if known.get("query") != query else "the data changed"
        detail = (f"the result changed ({changed}): it returned {len(rows)} row(s), the original result had {count}"
                  + (f"; {diff}" if diff else "")
                  + ". If the new result is right, say 'accept results' to the bot")
        return "failed", detail

    def accept(self, keys: Sequence[str] | None = None) -> int:
        """Forget the original results (all, or ``keys``): the next check records the current ones."""
        data = self._load()
        drop = list(data) if keys is None else [k for k in keys if k in data]
        for k in drop:
            del data[k]
        if drop:
            self._save(data)
        return len(drop)
