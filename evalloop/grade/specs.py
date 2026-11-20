"""Eval-spec files: how SQL, RAG and agent evals reach the live loop without being Python functions.

The watcher grades Python functions by saving them. SQL queries, retrieval sets and agent tasks are
not functions you save, so they arrive instead as a small JSON **spec** dropped in the watched
folder — ``*.eval.json`` with a ``kind``:

* ``sql``   — run generated queries against a SQLite database (a path you point at, or inline setup)
              and compare result sets to a reference query (EL-311's execution-match grader), or to
              the rows it should return, written inline (``expected``) or in a CSV (``expected_csv``,
              first line the header). ``generated_env`` names a ``.env`` variable, and ``generated_file``
              a ``.sql`` file, to test the query the app really uses, so the spec never goes stale
              when the query changes;
* ``rag``   — recall@k over the passages each query actually retrieved, with a Wilson CI (EL-312);
* ``qa``    — short factual answers against the accepted answers listed per item, normalised
              (Indian amounts, dates, durations) or matched exactly as identifiers (A3, EL-208);
* ``extraction`` — structured output validated against a JSON Schema, then scored field by field
              with a comparator per field type, blank kept apart from wrong (A5, EL-208);
* ``agent`` — verify the real end state of a scratch database against checks, ignoring the agent's
              own claim (EL-314);
* ``agent_behavior`` — for an agent with no external end state (a chat/tool agent), run its loop
              against a scripted stand-in LLM and grade its *behaviour* — reached an answer, called a
              tool, stayed within a step budget (trajectory; no API key needed).

Each kind calls the already-built grader; this module only parses the spec and shapes the result.
It writes nothing to the metric store — the session renders the cases straight onto the bot. A live
Postgres/MySQL connection slots in where ``sqlite`` is read today (the connectors exist, EL-308);
until then a SQLite file is the "live connection", and a missing or malformed spec is a stated error,
never a silent skip.
"""

from __future__ import annotations

import csv
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from evalloop.grade.end_state import (
    AgentClaim,
    FileAbsent,
    FileContains,
    FileExists,
    NoRows,
    RESETTABLE_FACT,
    RowsEqual,
    StateCheck,
    verify_end_state,
)
from evalloop.grade.rag_recall import RecallQuery, measure_recall_at_k
from evalloop.grade.dbcheck import ENV_FILES, env_value
from evalloop.stats.proportions import wilson_interval
from evalloop.grade.deterministic import (
    FieldKind,
    FieldSpec,
    IdentifierKind,
    grade_answer,
    grade_record,
    summarize_records,
)
from evalloop.grade.sql_execution import Snapshot, build_snapshot, grade_sql, grade_sql_rows
from evalloop.grade.trajectory import (
    BehaviourCheck,
    MaxSteps,
    OnlyKnownTools,
    ReachedAnswer,
    ReplyContains,
    ToolCalled,
    grade_behaviour,
    run_agent_chat,
)

__all__ = ["SpecCase", "SpecResult", "SpecError", "SPEC_SUFFIX", "grade_spec_file"]

SPEC_SUFFIX = ".eval.json"


class SpecError(Exception):
    """A spec that cannot be run, with a reason the driver prints. Never a silent skip."""


@dataclass(frozen=True, slots=True)
class SpecCase:
    """One graded item inside a spec: a name, a verdict, and the detail behind it."""

    name: str
    verdict: str   # "passed" | "failed" | "inconclusive"
    detail: str


@dataclass(frozen=True, slots=True)
class SpecResult:
    """The outcome of one spec file: which kind, which situation, and the per-item verdicts."""

    kind: str
    situation: str
    cases: tuple[SpecCase, ...]

    @property
    def outcome(self) -> str:
        if any(c.verdict == "failed" for c in self.cases):
            return "problem"
        if any(c.verdict == "passed" for c in self.cases):
            return "clean"
        return "undecided"


def _require(data: dict[str, object], key: str, where: str) -> object:
    if key not in data:
        raise SpecError(f"{where} spec needs a {key!r} field")
    return data[key]


def grade_spec_file(path: str | Path) -> SpecResult:
    """Parse and grade one ``*.eval.json`` spec. Dispatches on ``kind``."""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecError(f"{p.name}: not readable JSON ({exc})") from exc
    if not isinstance(raw, dict):
        raise SpecError(f"{p.name}: a spec must be a JSON object")
    kind = raw.get("kind")
    if kind == "sql":
        return _grade_sql_spec(raw, base=p.parent)
    if kind == "rag":
        return _grade_rag_spec(raw)
    if kind == "qa":
        return _grade_qa_spec(raw)
    if kind == "extraction":
        return _grade_extraction_spec(raw, base=p.parent)
    if kind == "agent":
        return _grade_agent_spec(raw)
    if kind == "agent_behavior":
        return _grade_agent_behaviour_spec(raw, base=p.parent)
    raise SpecError(f"{p.name}: unknown kind {kind!r}; expected 'sql', 'rag', 'qa', 'extraction', 'agent' or 'agent_behavior'")


# -- SQL -------------------------------------------------------------------------------

def _open_sqlite(data: dict[str, object], base: Path) -> Snapshot:
    """A read-only snapshot from a live SQLite file (``sqlite``) or inline setup (``sqlite_setup``)."""
    if "sqlite" in data:
        path = base / str(data["sqlite"])
        if not path.exists():
            raise SpecError(f"sqlite database {path} does not exist")
        return Snapshot(path)
    if "sqlite_setup" in data:
        scratch = Path(tempfile.mkdtemp()) / "spec.sqlite"
        return build_snapshot(scratch, str(data["sqlite_setup"]))
    raise SpecError("sql spec needs 'sqlite' (a path to a live DB) or 'sqlite_setup' (inline SQL)")


def _expected_rows(item: dict[str, object], base: Path, i: int) -> list[list[object]] | None:
    """The rows a query should return: inline ``expected`` (a list of rows) or ``expected_csv``
    (a CSV path relative to the spec, its first line the header). None when neither is given."""
    if "expected" in item:
        rows = item["expected"]
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            raise SpecError(f"sql query {i} 'expected' must be a list of rows, each a list of values")
        return [list(r) for r in rows]
    if "expected_csv" in item:
        path = base / str(item["expected_csv"])
        try:
            with path.open(newline="", encoding="utf-8-sig") as handle:
                table = [row for row in csv.reader(handle) if row]
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            raise SpecError(f"sql query {i}: cannot read expected_csv {path.name} ({exc})") from exc
        return [list(r) for r in table[1:]]  # the first line is the header
    return None


def _generated(item: dict[str, object], base: Path, i: int) -> str:
    """The query under test: written in the spec, or read from the project's ``.env``."""
    if "generated" in item:
        return str(item["generated"])
    if "generated_file" in item:
        path = base / str(item["generated_file"])
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise SpecError(f"sql query {i}: cannot read generated_file {path.name} ({exc})") from exc
        query = text.strip().rstrip(";").strip()
        if not query:
            raise SpecError(f"sql query {i}: generated_file {path.name} is empty")
        return query
    if "generated_env" in item:
        name = str(item["generated_env"])
        configured = env_value(base, name)
        if configured is None:
            raise SpecError(
                f"sql query {i}: {name} is not set to a SQL query in {' or '.join(ENV_FILES)} next to the spec"
            )
        return configured
    raise SpecError(f"sql query {i} needs a 'generated' query, a 'generated_file' (.sql) or a 'generated_env' variable name")


def _grade_sql_spec(data: dict[str, object], *, base: Path) -> SpecResult:
    queries = _require(data, "queries", "sql")
    if not isinstance(queries, list) or not queries:
        raise SpecError("sql spec 'queries' must be a non-empty list")
    snapshot = _open_sqlite(data, base)
    cases: list[SpecCase] = []
    try:
        for i, item in enumerate(queries):
            if not isinstance(item, dict):
                raise SpecError(f"sql query {i} must be an object")
            generated = _generated(item, base, i)
            expected = _expected_rows(item, base, i)
            if expected is not None and item.get("reference") is not None:
                raise SpecError(f"sql query {i}: give a 'reference' query or expected rows, not both")
            if expected is not None:
                ordered = item.get("ordered")
                grade = grade_sql_rows(generated, snapshot=snapshot, expected=expected,
                                       ordered=bool(ordered) if ordered is not None else None)
            else:
                grade = grade_sql(
                    generated,
                    snapshot=snapshot,
                    reference=str(item["reference"]) if item.get("reference") is not None else None,
                    question=str(item["question"]) if item.get("question") is not None else None,
                )
            verdict, detail = grade.verdict.value, grade.detail
            reference = item.get("reference")
            if verdict == "passed" and reference is not None:
                blind = _undistinguished_boundaries(str(reference), snapshot)
                if blind:
                    verdict = "inconclusive"
                    detail = (
                        f"{detail}, but the data cannot tell the boundary apart: the reference with "
                        f"{', '.join(blind)} returns the same rows, so a wrong boundary would pass too. "
                        "Seed a row exactly on the boundary (A:36: \"wrong queries pass by coincidence\")"
                    )
            cases.append(SpecCase(str(item.get("name", f"query {i + 1}")), verdict, detail))
    finally:
        snapshot.close()
    return SpecResult("sql", "sql_generation", tuple(cases))


#: Comparison operators and the off-by-one neighbour a plausible wrong query uses instead (A:36's
#: ``>`` vs ``>=``). ``<>`` is not-equal, not a boundary, so it is matched first and left alone.
_BOUNDARY_SWAP = {">": ">=", ">=": ">", "<": "<=", "<=": "<"}
_COMPARISON = re.compile(r"<>|>=|<=|>|<")
_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")


def _boundary_mutants(sql: str) -> list[tuple[str, str]]:
    """Every single-operator boundary swap of ``sql`` outside string literals: ``(label, mutant)``."""
    literals = [(m.start(), m.end()) for m in _STRING_LITERAL.finditer(sql)]
    mutants: list[tuple[str, str]] = []
    for match in _COMPARISON.finditer(sql):
        op = match.group()
        if op == "<>" or any(start <= match.start() < end for start, end in literals):
            continue
        swapped = _BOUNDARY_SWAP[op]
        mutants.append((f"`{op}` swapped for `{swapped}`", sql[: match.start()] + swapped + sql[match.end() :]))
    return mutants


def _undistinguished_boundaries(reference: str, snapshot: Snapshot) -> list[str]:
    """The boundary swaps of ``reference`` that the seeded data cannot tell from the reference itself.

    A pass on execution match is only as strong as the rows seeded (A:36). If moving a boundary by
    one (``>`` to ``>=``) returns the same result set, then a generated query with that very mistake
    passes too, so the pass shows nothing about the boundary.
    """
    return [
        label
        for label, mutant in _boundary_mutants(reference)
        if grade_sql(mutant, snapshot=snapshot, reference=reference).verdict.value == "passed"
    ]


# -- RAG -------------------------------------------------------------------------------

class _FixedRetriever:
    """Returns the passages each query *actually* retrieved, as recorded in the spec."""

    def __init__(self, table: dict[str, list[str]]) -> None:
        self._table = table

    def retrieve(self, query: RecallQuery, k: int) -> Sequence[str]:
        return self._table.get(query.query_id, [])[:k]


def _grade_rag_spec(data: dict[str, object]) -> SpecResult:
    raw_queries = _require(data, "queries", "rag")
    if not isinstance(raw_queries, list) or not raw_queries:
        raise SpecError("rag spec 'queries' must be a non-empty list")
    k = int(str(_require(data, "k", "rag")))
    model = str(data.get("embedding_model", "")) or "unspecified"
    queries: list[RecallQuery] = []
    table: dict[str, list[str]] = {}
    for i, q in enumerate(raw_queries):
        if not isinstance(q, dict) or "query_id" not in q or "gold_ids" not in q:
            raise SpecError(f"rag query {i} needs 'query_id' and 'gold_ids'")
        qid = str(q["query_id"])
        queries.append(RecallQuery(qid, tuple(str(g) for g in q["gold_ids"]), str(q.get("text", ""))))
        table[qid] = [str(r) for r in q.get("retrieved", [])]
    recall = measure_recall_at_k(queries, k=k, embedding_model=model, retriever=_FixedRetriever(table))

    min_recall = data.get("min_recall")
    if min_recall is None:
        verdict, detail = "inconclusive", f"{recall.describe()} — no 'min_recall' set, so measured not gated"
    else:
        # Gate on the interval, not the point estimate: when the interval contains the bar, the data has
        # not shown which side recall is on (C:49: overlapping intervals mean "no gap had been demonstrated").
        bar = float(str(min_recall))
        if recall.interval.lower >= bar:
            verdict, detail = "passed", f"{recall.describe()} vs min_recall {min_recall}: the whole interval clears it"
        elif recall.interval.upper < bar:
            verdict, detail = "failed", f"{recall.describe()} vs min_recall {min_recall}: the whole interval is below it"
        else:
            verdict = "inconclusive"
            detail = (
                f"{recall.describe()} vs min_recall {min_recall}: the interval contains the bar, so these "
                f"{recall.total_gold} gold passages cannot say which side recall is on; add labelled queries"
            )
    return SpecResult("rag", "rag_answer", (SpecCase(f"recall@{k}", verdict, detail),))


# -- qa and extraction: the deterministic rung (A3, A5) ---------------------------------

def _identifier_kind(raw: object, where: str) -> IdentifierKind | None:
    if raw is None:
        return None
    try:
        return IdentifierKind(str(raw).lower())
    except ValueError:
        raise SpecError(f"{where}: unknown identifier {raw!r}; expected one of {', '.join(k.value for k in IdentifierKind)}") from None


def _with_wilson(cases: list[SpecCase], passed: int, decided: int, label: str) -> None:
    """C1, both records' companion: the pass rate with its Wilson interval, as its own line."""
    if decided:
        ci = wilson_interval(passed, decided)
        cases.append(SpecCase(label, "inconclusive",
                              f"{passed}/{decided} = {ci.estimate:.1%}, 95% Wilson CI [{ci.lower:.1%}, {ci.upper:.1%}] (C1)"))


def _grade_qa_spec(data: dict[str, object]) -> SpecResult:
    items = _require(data, "items", "qa")
    if not isinstance(items, list) or not items:
        raise SpecError("qa spec 'items' must be a non-empty list")
    cases: list[SpecCase] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict) or "output" not in item or "accepted" not in item:
            raise SpecError(f"qa item {i} needs 'output' and 'accepted' (a list of the right answers for that item)")
        accepted = item["accepted"]
        if not isinstance(accepted, list) or not accepted:
            raise SpecError(f"qa item {i}: 'accepted' lists every right answer for this item (A:110), at least one")
        grade = grade_answer(
            str(item["output"]), [str(a) for a in accepted],
            identifier=_identifier_kind(item.get("identifier"), f"qa item {i}"),
            pattern=str(item["pattern"]) if item.get("pattern") is not None else None,
            multi_word=bool(item.get("multi_word", False)),
        )
        cases.append(SpecCase(str(item.get("question", f"item {i + 1}")), grade.verdict.value, grade.detail))
    _with_wilson(cases, sum(c.verdict == "passed" for c in cases), sum(c.verdict != "inconclusive" for c in cases),
                 "normalised exact match rate")
    return SpecResult("qa", "qa_answer", tuple(cases))


def _field_spec(raw: object, where: str) -> FieldSpec:
    if not isinstance(raw, dict) or "name" not in raw or "kind" not in raw:
        raise SpecError(f"{where} needs 'name' and 'kind'")
    try:
        kind = FieldKind(str(raw["kind"]))
    except ValueError:
        raise SpecError(f"{where}: unknown kind {raw['kind']!r}; expected one of {', '.join(k.value for k in FieldKind)}") from None
    items = raw.get("item_fields", [])
    if not isinstance(items, list):
        raise SpecError(f"{where}: 'item_fields' must be a list")
    try:
        return FieldSpec(
            name=str(raw["name"]), kind=kind, identifier=_identifier_kind(raw.get("identifier"), where),
            pattern=str(raw["pattern"]) if raw.get("pattern") is not None else None,
            must_be_right=bool(raw.get("must_be_right", False)),
            item_fields=tuple(_field_spec(sub, f"{where}.item_fields[{j}]") for j, sub in enumerate(items)),
        )
    except ValueError as exc:
        raise SpecError(f"{where}: {exc}") from exc


def _grade_extraction_spec(data: dict[str, object], *, base: Path) -> SpecResult:
    raw_fields = _require(data, "fields", "extraction")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise SpecError("extraction spec 'fields' must be a non-empty list of {name, kind}")
    contract = [_field_spec(f, f"extraction field {i}") for i, f in enumerate(raw_fields)]
    schema = data.get("schema")
    if isinstance(schema, str):
        try:
            schema = json.loads((base / schema).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SpecError(f"extraction spec: cannot read schema {schema} ({exc})") from exc
    if schema is not None and not isinstance(schema, dict):
        raise SpecError("extraction spec 'schema' must be a JSON Schema object or a path to one")
    items = _require(data, "items", "extraction")
    if not isinstance(items, list) or not items:
        raise SpecError("extraction spec 'items' must be a non-empty list of {output, reference}")
    grades = []
    for i, item in enumerate(items):
        if not isinstance(item, dict) or "output" not in item or not isinstance(item.get("reference"), dict):
            raise SpecError(f"extraction item {i} needs 'output' and a 'reference' object")
        grades.append(grade_record(item["output"], item["reference"], contract, schema=schema))
    summary = summarize_records(grades)
    cases: list[SpecCase] = []
    if summary.schema_valid is not None:
        bad = [f"item {i + 1}: {g.schema_errors[0]}" for i, g in enumerate(grades) if g.schema_errors]
        ci = summary.schema_valid
        what = "valid against the schema" if schema is not None else "parsed as a JSON object (no schema given)"
        cases.append(SpecCase("schema validity" if schema is not None else "parses", "failed" if bad else "passed",
                              f"{ci.estimate:.0%} {what}, Wilson CI [{ci.lower:.0%}, {ci.upper:.0%}]"
                              + (f"; first: {bad[0]}" if bad else "") + " (a parse failure is a formatting bug, A:182)"))
    gated = {spec.name for spec in contract if spec.must_be_right}
    for fs in summary.fields:
        first = next((f.detail for g in grades for f in g.fields
                      if f.name == fs.name and f.status.value in ("wrong", "blank")), "")
        verdict = "failed" if fs.wrong or fs.blank else "inconclusive" if fs.inconclusive else "passed"
        acc = (f"{fs.accuracy.estimate:.0%} correct, Wilson CI [{fs.accuracy.lower:.0%}, {fs.accuracy.upper:.0%}]"
               if fs.accuracy is not None else "undecided")
        cases.append(SpecCase(
            f"{fs.name}{' (must be right)' if fs.name in gated else ''}", verdict,
            f"{acc}; {fs.wrong} wrong, {fs.blank} blank, {fs.inconclusive} undecided of {fs.n}" + (f"; first: {first}" if first else ""),
        ))
    if summary.whole_object is not None:
        w = summary.whole_object
        cases.append(SpecCase("whole object", "inconclusive",
                              f"{w.estimate:.0%} of objects fully right; the per-field lines say where to look (A5)"))
    return SpecResult("extraction", "structured_extraction", tuple(cases))


# -- agent -----------------------------------------------------------------------------

def _build_check(i: int, ch: object) -> StateCheck:
    if not isinstance(ch, dict) or "type" not in ch:
        raise SpecError(f"agent check {i} needs a 'type'")
    kind = str(ch["type"])
    name = str(ch.get("name", f"check {i + 1}"))
    if kind == "no_rows":
        return NoRows(name, str(_require(ch, "sql", "no_rows check")))
    if kind == "rows_equal":
        expected = _require(ch, "expected", "rows_equal check")
        if not isinstance(expected, list):
            raise SpecError("rows_equal 'expected' must be a list of rows")
        rows = [tuple(r) for r in expected if isinstance(r, list)]
        return RowsEqual(name, str(_require(ch, "sql", "rows_equal check")), rows, bool(ch.get("ordered", False)))
    if kind == "file_exists":
        return FileExists(name, str(_require(ch, "path", "file_exists check")))
    if kind == "file_absent":
        return FileAbsent(name, str(_require(ch, "path", "file_absent check")))
    if kind == "file_contains":
        return FileContains(name, str(_require(ch, "path", "file_contains check")), str(_require(ch, "text", "file_contains check")))
    raise SpecError(f"agent check {i}: unknown type {kind!r}")


def _grade_agent_spec(data: dict[str, object]) -> SpecResult:
    raw_checks = _require(data, "checks", "agent")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise SpecError("agent spec 'checks' must be a non-empty list")
    checks = [_build_check(i, ch) for i, ch in enumerate(raw_checks)]

    snapshot: Snapshot | None = None
    root = Path(str(data["root"])) if data.get("root") else None
    if "sqlite_setup" in data:
        scratch = Path(tempfile.mkdtemp()) / "agent.sqlite"
        snapshot = build_snapshot(scratch, str(data["sqlite_setup"]))

    claim_raw = data.get("claim")
    claim = None
    if isinstance(claim_raw, dict):
        claim = AgentClaim(bool(claim_raw.get("done", False)), str(claim_raw.get("message", "")))
    try:
        grade = verify_end_state(
            checks,
            db=snapshot,
            root=root,
            claim=claim,
            session_facts={RESETTABLE_FACT: True},  # the scratch snapshot IS a clean reset
            require_resettable=True,
        )
    finally:
        if snapshot is not None:
            snapshot.close()
    cases = tuple(SpecCase(r.name, "passed" if r.ok else "failed", r.detail) for r in grade.checks)
    if not cases:
        cases = (SpecCase("end_state", grade.verdict.value, grade.detail),)
    return SpecResult("agent", "agent_action", cases)


# -- agent behaviour (trajectory, no end state) ----------------------------------------

def _build_behaviour_check(i: int, ch: object) -> BehaviourCheck:
    if not isinstance(ch, dict) or "type" not in ch:
        raise SpecError(f"behaviour check {i} needs a 'type'")
    kind = str(ch["type"])
    if kind == "reached_answer":
        return ReachedAnswer()
    if kind == "reply_contains":
        return ReplyContains(str(_require(ch, "text", "reply_contains check")))
    if kind == "tool_called":
        return ToolCalled(str(_require(ch, "name", "tool_called check")))
    if kind == "max_steps":
        return MaxSteps(int(str(_require(ch, "limit", "max_steps check"))))
    if kind == "only_known_tools":
        known = _require(ch, "known", "only_known_tools check")
        if not isinstance(known, list):
            raise SpecError("only_known_tools 'known' must be a list of tool names")
        return OnlyKnownTools(tuple(str(t) for t in known))
    raise SpecError(f"behaviour check {i}: unknown type {kind!r}")


def _grade_agent_behaviour_spec(data: dict[str, object], *, base: Path) -> SpecResult:
    module = base / str(_require(data, "module", "agent_behavior"))
    if not module.exists():
        raise SpecError(f"agent module {module} does not exist")
    entry = str(data.get("entry", "chat"))
    user = str(_require(data, "user", "agent_behavior"))
    system = str(data["system"]) if data.get("system") else None
    raw_script = data.get("script")
    if raw_script is not None and not isinstance(raw_script, list):
        raise SpecError("agent_behavior 'script' must be a list of turns")
    script = [t for t in (raw_script or []) if isinstance(t, dict)]
    raw_checks = _require(data, "checks", "agent_behavior")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise SpecError("agent_behavior spec 'checks' must be a non-empty list")
    checks = [_build_behaviour_check(i, ch) for i, ch in enumerate(raw_checks)]
    try:
        trajectory = run_agent_chat(module, entry, user=user, script=script, system=system)
    except (ImportError, AttributeError) as exc:  # a spec that names the wrong module/entry: config error
        raise SpecError(f"cannot run agent {module.name}::{entry} — {type(exc).__name__}: {exc}") from exc
    except Exception as exc:  # the AGENT's own code raised — that is the agent failing, not EvalLoop
        detail = f"the agent raised {type(exc).__name__}: {exc}"
        return SpecResult("agent_behavior", "agent_action", (SpecCase("the agent ran without crashing", "failed", detail),))
    grade = grade_behaviour(trajectory, checks)
    cases = tuple(SpecCase(r.name, "passed" if r.ok else "failed", r.detail) for r in grade.checks)
    return SpecResult("agent_behavior", "agent_action", cases)
