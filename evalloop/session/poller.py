"""A stdlib filesystem poller: walk + stat + content-hash, and report what changed since last time.

This is the cheapest, most exact sensor (``ARCHITECTURE.md`` §4.1): reading a file from disk is
free and precise, where a screen frame is a lossy, costly guess. It walks a working tree skipping
dot-directories, virtualenvs and the usual build noise, hashes each Python source file and each
project data file the sandbox carries (templates, SQL scripts, fixtures), and diffs two snapshots.
The project's ``.env`` files and SQLite databases are watched by size and modification time only:
a ``.env`` can hold credentials, so its bytes are never read here, and a database can be large. No ``watchdog``, no OS file-event API — a poll loop over ``os.scandir``, per the
project's standalone/stdlib-first rule.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

from evalloop.run import is_data_file

__all__ = ["Snapshot", "snapshot", "changed_files", "is_env_file", "is_database_file"]

_DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")


def is_env_file(name: str) -> bool:
    """``.env``, ``.env.example``, ``.env.local``: where a project keeps settings like its SQL query."""
    return name == ".env" or name.startswith(".env.")


def is_database_file(name: str) -> bool:
    return name.lower().endswith(_DB_SUFFIXES)


def _stat(path: Path) -> str | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return f"stat:{info.st_mtime_ns}:{info.st_size}"

# A snapshot maps a repo-relative POSIX path to the hash of that file's bytes.
Snapshot = dict[str, str]

_VENV_MARKER = "pyvenv.cfg"
_SKIP_DIRS = frozenset({"__pycache__", "node_modules", "build", "dist", ".git", ".evalloop"})


def _hash(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def snapshot(root: str | os.PathLike[str], exclude: Sequence[str | os.PathLike[str]] = ()) -> Snapshot:
    """Hash every evaluable file under ``root``. Deterministic; dot-dirs, venvs and ``exclude`` skipped.

    ``exclude`` is for EvalLoop's own output (a metric store inside the repository), which would
    otherwise change on every run and trigger the next one.
    """
    base = Path(root)
    result: Snapshot = {}
    skipped = {os.path.realpath(p) for p in exclude}
    for directory, dirnames, filenames in os.walk(base):
        if _VENV_MARKER in filenames or os.path.realpath(directory) in skipped:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS)
        for name in sorted(filenames):
            # Python source to grade as functions, eval-spec files for SQL / RAG / agents, and the data
            # files tests read; .env files and databases by stat alone (never their bytes).
            path = Path(directory) / name
            if is_env_file(name) or is_database_file(name):
                digest = _stat(path)
            elif name.endswith(".py") or name.endswith(".eval.json") or is_data_file(name):
                digest = _hash(path)
            else:
                continue
            if digest is not None:
                rel = path.relative_to(base).as_posix()
                result[rel] = digest
    return result


def changed_files(before: Snapshot, after: Snapshot) -> tuple[str, ...]:
    """The files that were added, removed or modified between two snapshots, sorted and stable."""
    changed = {path for path, digest in after.items() if before.get(path) != digest}
    changed |= {path for path in before if path not in after}
    return tuple(sorted(changed))
