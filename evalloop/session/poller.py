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

import fnmatch
import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

from evalloop.run import is_data_file

__all__ = ["GitIgnore", "HashCache", "Snapshot", "snapshot", "changed_files", "is_env_file", "is_database_file"]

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


#: path -> (mtime_ns, size, digest): a file is re-hashed only when its stat changes (T18.2).
HashCache = dict[str, tuple[int, int, str]]


def _hash(path: str, cache: HashCache | None = None) -> str | None:
    try:
        info = os.stat(path)
        if cache is not None:
            hit = cache.get(path)
            if hit is not None and hit[0] == info.st_mtime_ns and hit[1] == info.st_size:
                return hit[2]
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return None
    if cache is not None:
        cache[path] = (info.st_mtime_ns, info.st_size, digest)
    return digest


class GitIgnore:
    """The project's root ``.gitignore``, read with stdlib ``fnmatch`` (T18.3).

    The common subset: blank lines and ``#`` comments skipped; ``!`` re-includes; a trailing ``/``
    matches directories only; a pattern with a ``/`` before its end is anchored at the root, one
    without matches a name at any depth; ``**`` matches across directories. Later lines win, as in
    git. Nested ``.gitignore`` files and the global excludes file are not read.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.rules: list[tuple[bool, bool, bool, str]] = []  # (negate, dir_only, anchored, pattern)
        try:
            lines = (Path(root) / ".gitignore").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return
        for line in lines:
            text = line.rstrip()
            if not text or text.startswith("#"):
                continue
            negate = text.startswith("!")
            text = text[1:] if negate else text
            dir_only = text.endswith("/")
            text = text.rstrip("/")
            anchored = "/" in text
            self.rules.append((negate, dir_only, anchored, text.lstrip("/")))

    def ignored(self, rel: str, is_dir: bool = False) -> bool:
        name = rel.rsplit("/", 1)[-1]
        verdict = False
        for negate, dir_only, anchored, pattern in self.rules:
            if dir_only and not is_dir:
                continue
            if anchored:
                hit = fnmatch.fnmatchcase(rel, pattern) or fnmatch.fnmatchcase(rel, pattern.replace("**/", ""))
            else:
                hit = fnmatch.fnmatchcase(name, pattern)
            if hit:
                verdict = not negate
        return verdict


def snapshot(
    root: str | os.PathLike[str],
    exclude: Sequence[str | os.PathLike[str]] = (),
    cache: HashCache | None = None,
) -> Snapshot:
    """Hash every evaluable file under ``root``. Deterministic; dot-dirs, venvs, ``.gitignore``d
    paths and ``exclude`` skipped.

    ``exclude`` is for EvalLoop's own output (a metric store inside the repository), which would
    otherwise change on every run and trigger the next one. ``cache`` carries hashes between calls,
    so an unchanged file costs one ``stat``, not a read. A ``.env`` file is watched even when
    ignored: ignoring it is what keeps it out of git, not out of the project.
    """
    base = Path(root)
    result: Snapshot = {}
    skipped = {os.path.realpath(p) for p in exclude}
    ignore = GitIgnore(base)
    for directory, dirnames, filenames in os.walk(base):
        if _VENV_MARKER in filenames or os.path.realpath(directory) in skipped:
            dirnames[:] = []
            continue
        # Strings, not Path objects, in this loop: pathlib's relative_to was most of a 5k-file poll.
        here = os.path.relpath(directory, base)
        prefix = "" if here == "." else here.replace(os.sep, "/") + "/"
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS
                             and not ignore.ignored(prefix + d, is_dir=True))
        for name in sorted(filenames):
            if ignore.rules and not is_env_file(name) and ignore.ignored(prefix + name):
                continue
            # Python source to grade as functions, eval-spec files for SQL / RAG / agents, and the data
            # files tests read; .env files and databases by stat alone (never their bytes).
            path = os.path.join(directory, name)
            if is_env_file(name) or is_database_file(name):
                digest = _stat(Path(path))
            elif name.endswith(".py") or name.endswith(".eval.json") or is_data_file(name):
                digest = _hash(path, cache)
            else:
                continue
            if digest is not None:
                result[prefix + name] = digest
    return result


def changed_files(before: Snapshot, after: Snapshot) -> tuple[str, ...]:
    """The files that were added, removed or modified between two snapshots, sorted and stable."""
    changed = {path for path, digest in after.items() if before.get(path) != digest}
    changed |= {path for path in before if path not in after}
    return tuple(sorted(changed))
