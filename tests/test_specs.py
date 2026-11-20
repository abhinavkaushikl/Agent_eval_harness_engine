"""Eval specs: SQL / RAG / agent evals reach the live loop as ``*.eval.json`` and grade correctly.

The load-bearing proofs: a correct SQL query passes and a wrong one fails by execution match; recall@k
is gated against the spec's own threshold and carries its interval; the agent grader reads the real
end state and ignores the agent's claim; and an unknown or malformed spec is a stated error.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evalloop.grade.specs import SpecError, grade_spec_file


def _write(tmp: Path, name: str, spec: dict[str, object]) -> Path:
    path = tmp / name
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


_SETUP = "CREATE TABLE o(id INT, total INT, c TEXT); INSERT INTO o VALUES (1,120,'US'),(2,90,'US'),(3,300,'GB');"


def test_sql_spec_passes_correct_and_fails_wrong(tmp_path: Path) -> None:
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [
            {"name": "ok", "reference": "SELECT id FROM o WHERE c='US'", "generated": "SELECT id FROM o WHERE c = 'US'"},
            {"name": "bad", "reference": "SELECT id FROM o WHERE c='US'", "generated": "SELECT id FROM o WHERE total>100"},
        ]})
    result = grade_spec_file(path)
    assert result.kind == "sql" and result.situation == "sql_generation"
    assert [c.verdict for c in result.cases] == ["passed", "failed"]
    assert result.outcome == "problem"


def test_sql_spec_hallucinated_column_hard_fails(tmp_path: Path) -> None:
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [{"name": "halluc", "reference": "SELECT id FROM o", "generated": "SELECT nope FROM o"}]})
    (case,) = grade_spec_file(path).cases
    assert case.verdict == "failed" and "no such column" in case.detail


def test_rag_spec_gates_recall_against_the_specs_threshold(tmp_path: Path) -> None:
    spec = {"kind": "rag", "k": 2, "embedding_model": "bge-small", "min_recall": 0.9,
            "queries": [
                {"query_id": "q1", "gold_ids": ["p1"], "retrieved": ["p1", "p9"]},
                {"query_id": "q2", "gold_ids": ["p4"], "retrieved": ["p7", "p4"]},
                {"query_id": "q3", "gold_ids": ["p2"], "retrieved": ["p9", "p8"]}]}
    (case,) = grade_spec_file(_write(tmp_path, "r.eval.json", spec)).cases
    # 2/3 = 0.667 is below 0.9, but its Wilson interval [0.208, 0.939] contains 0.9: three gold
    # passages cannot say which side recall is on (C:49), so the spec is measured, not failed.
    assert case.verdict == "inconclusive" and "contains the bar" in case.detail
    assert "recall@2" in case.detail and "[" in case.detail  # carries its interval


def _recall_spec(hits: int, misses: int, bar: float) -> dict[str, object]:
    queries = [{"query_id": f"h{i}", "gold_ids": [f"g{i}"], "retrieved": [f"g{i}"]} for i in range(hits)]
    queries += [{"query_id": f"m{i}", "gold_ids": [f"g{i}"], "retrieved": ["x"]} for i in range(misses)]
    return {"kind": "rag", "k": 1, "embedding_model": "m", "min_recall": bar, "queries": queries}


def test_rag_spec_fails_only_when_the_whole_interval_is_below_the_bar(tmp_path: Path) -> None:
    (case,) = grade_spec_file(_write(tmp_path, "r.eval.json", _recall_spec(1, 19, 0.8))).cases
    assert case.verdict == "failed" and "whole interval is below" in case.detail


def test_rag_spec_passes_only_when_the_whole_interval_clears_the_bar(tmp_path: Path) -> None:
    (case,) = grade_spec_file(_write(tmp_path, "r.eval.json", _recall_spec(40, 0, 0.8))).cases
    assert case.verdict == "passed" and "whole interval clears" in case.detail


def test_sql_pass_the_data_cannot_tell_from_a_boundary_slip_is_inconclusive(tmp_path: Path) -> None:
    """A:36: with no row exactly on 100, `total>=100` and `total>100` return the same rows."""
    query = {"name": "big", "reference": "SELECT id FROM o WHERE total>100", "generated": "SELECT id FROM o WHERE total>=100"}
    (case,) = grade_spec_file(_write(tmp_path, "s.eval.json", {"kind": "sql", "sqlite_setup": _SETUP, "queries": [query]})).cases
    assert case.verdict == "inconclusive" and "`>` swapped for `>=`" in case.detail and "A:36" in case.detail


def test_sql_boundary_seeded_on_the_edge_is_caught_and_a_correct_query_passes(tmp_path: Path) -> None:
    setup = _SETUP + " INSERT INTO o VALUES (4,100,'US');"
    queries = [
        {"name": "slip", "reference": "SELECT id FROM o WHERE total>100", "generated": "SELECT id FROM o WHERE total>=100"},
        {"name": "right", "reference": "SELECT id FROM o WHERE total>100", "generated": "SELECT id FROM o WHERE 100<total"},
        {"name": "literal", "reference": "SELECT id FROM o WHERE c<>'<'", "generated": "SELECT id FROM o WHERE c!='<'"},
    ]
    cases = grade_spec_file(_write(tmp_path, "s.eval.json", {"kind": "sql", "sqlite_setup": setup, "queries": queries})).cases
    assert [c.verdict for c in cases] == ["failed", "passed", "passed"]


def test_rag_spec_without_threshold_is_measured_not_gated(tmp_path: Path) -> None:
    spec = {"kind": "rag", "k": 1, "embedding_model": "m",
            "queries": [{"query_id": "q1", "gold_ids": ["p1"], "retrieved": ["p1"]}]}
    (case,) = grade_spec_file(_write(tmp_path, "r.eval.json", spec)).cases
    assert case.verdict == "inconclusive" and "no 'min_recall'" in case.detail


def test_agent_spec_reads_real_state_and_ignores_the_claim(tmp_path: Path) -> None:
    spec = {"kind": "agent",
            "sqlite_setup": "CREATE TABLE orders(id INT, status TEXT); INSERT INTO orders VALUES (1,'shipped'),(2,'open');",
            "claim": {"done": True, "message": "all orders shipped"},
            "checks": [{"type": "no_rows", "name": "no open orders", "sql": "SELECT id FROM orders WHERE status='open'"}]}
    result = grade_spec_file(_write(tmp_path, "a.eval.json", spec))
    assert result.situation == "agent_action"
    (case,) = result.cases
    assert case.verdict == "failed"               # the claim said done; the real state says otherwise


def test_agent_spec_passes_when_the_state_is_actually_right(tmp_path: Path) -> None:
    spec = {"kind": "agent",
            "sqlite_setup": "CREATE TABLE orders(id INT, status TEXT); INSERT INTO orders VALUES (1,'shipped');",
            "checks": [{"type": "rows_equal", "name": "one shipped", "sql": "SELECT count(*) FROM orders", "expected": [[1]]}]}
    (case,) = grade_spec_file(_write(tmp_path, "a.eval.json", spec)).cases
    assert case.verdict == "passed"


def test_unknown_kind_is_a_stated_error(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="unknown kind"):
        grade_spec_file(_write(tmp_path, "x.eval.json", {"kind": "mystery"}))


def test_missing_live_sqlite_is_a_stated_error(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="does not exist"):
        grade_spec_file(_write(tmp_path, "s.eval.json", {
            "kind": "sql", "sqlite": "no_such.db",
            "queries": [{"generated": "SELECT 1", "reference": "SELECT 1"}]}))


# -- expected rows (inline or CSV) and the query the app is configured with ------------------------


def test_expected_rows_inline_pass_and_fail_with_the_differing_row(tmp_path: Path) -> None:
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [
            {"name": "us", "generated": "SELECT id, total FROM o WHERE c='US'", "expected": [[2, 90], [1, 120]]},
            {"name": "big", "generated": "SELECT id FROM o WHERE total >= 120", "expected": [[3]]},
        ]})
    ok, bad = grade_spec_file(path).cases
    assert ok.verdict == "passed" and "any order" in ok.detail
    assert bad.verdict == "failed" and "unexpected 1, first (1)" in bad.detail


def test_expected_csv_compares_text_cells_as_numbers_and_respects_order_by(tmp_path: Path) -> None:
    (tmp_path / "expected").mkdir()
    (tmp_path / "expected" / "by_total.csv").write_text("id,total,c\n3,300.0,GB\n1,120,US\n2,90,US\n", encoding="utf-8")
    (tmp_path / "expected" / "wrong_order.csv").write_text("id\n1\n2\n3\n", encoding="utf-8")
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [
            {"name": "by total", "generated": "SELECT id, total, c FROM o ORDER BY total DESC",
             "expected_csv": "expected/by_total.csv"},
            {"name": "order matters", "generated": "SELECT id FROM o ORDER BY total DESC",
             "expected_csv": "expected/wrong_order.csv"},
        ]})
    ok, bad = grade_spec_file(path).cases
    assert ok.verdict == "passed" and "ordered" in ok.detail
    assert bad.verdict == "failed" and "different order" in bad.detail


def test_a_spec_can_test_the_query_the_app_reads_from_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DATABASE_URL=postgres://u:hunter2@h/db\nSQL_QUERY=SELECT id FROM o WHERE c='GB'\n",
                                   encoding="utf-8")
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [{"name": "configured", "generated_env": "SQL_QUERY", "expected": [[3]]},
                    {"name": "not sql", "generated_env": "DATABASE_URL", "expected": [[3]]}]})
    with pytest.raises(SpecError, match="DATABASE_URL is not set to a SQL query"):
        grade_spec_file(path)
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [{"name": "configured", "generated_env": "SQL_QUERY", "expected": [[3]]}]})
    (case,) = grade_spec_file(path).cases
    assert case.verdict == "passed"


def test_reference_and_expected_rows_together_are_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "s.eval.json", {
        "kind": "sql", "sqlite_setup": _SETUP,
        "queries": [{"generated": "SELECT id FROM o", "reference": "SELECT id FROM o", "expected": [[1]]}]})
    with pytest.raises(SpecError, match="not both"):
        grade_spec_file(path)
