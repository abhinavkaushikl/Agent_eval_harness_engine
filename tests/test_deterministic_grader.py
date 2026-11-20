"""EL-208: rung 3, the deterministic grader (A3 normalised exact match, A5 field-level scoring).

The two acceptance tests pull in opposite directions, and holding both is the ticket: A3's worked
example normalises "₹1,50,000", "150000" and "1.5 lakh" to 150000, and A3's domain scenario matches
"HDFC0001234" exactly, never normalised. Every corpus number comes off a record (EL-015), and
nothing here calls a model: A3 and A5 both conflict with A4.
"""

from __future__ import annotations

import ast
import json
from decimal import Decimal
from pathlib import Path

import pytest

from evalloop.grade import deterministic
from evalloop.grade.deterministic import (
    CascadeRefused,
    DeterministicSettings,
    FieldKind,
    FieldSpec,
    FieldStatus,
    Handoff,
    IdentifierKind,
    check_identifier,
    default_settings,
    grade_answer,
    grade_record,
    hand_off,
    normalise_amount,
    normalise_answer,
    normalise_date,
    summarize_records,
    token_f1,
    validate_schema,
)
from evalloop.grade.specs import grade_spec_file
from evalloop.memory.case import Verdict
from evalloop.registry.loader import RECORDS_DIR, load_records


# -- the settings are the records' (EL-015), never literals ----------------------------------------


def test_settings_come_from_the_a3_and_a5_parameters() -> None:
    records = {r.id: r for r in load_records(RECORDS_DIR)}
    s = default_settings()
    a3, a5 = records["A3_normalised_exact_match"].parameters, records["A5_schema_field_scoring"].parameters
    assert a3 is not None and a5 is not None
    assert s.min_token_f1 == a3["min_token_f1"].value == 0.8  # A:111
    assert s.ifsc_pattern == a3["ifsc_pattern"].value  # A:109
    assert s.amount_tolerance == Decimal(str(a5["amount_tolerance"].value)) == 1  # A:183, within ₹1
    assert s.min_name_token_f1 == a5["min_name_token_f1"].value == 0.9  # A:183


def test_a_record_without_the_parameter_is_refused_not_defaulted() -> None:
    records = [r for r in load_records(RECORDS_DIR) if r.id != "A5_schema_field_scoring"]
    with pytest.raises(LookupError, match="A5_schema_field_scoring"):
        DeterministicSettings.from_records(records)


def test_nothing_in_the_module_reaches_a_model() -> None:
    """A3 and A5 conflict with A4: the module imports nothing that can call a model or the network."""
    tree = ast.parse(Path(deterministic.__file__).read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not {m for m in imported if m.startswith(("evalloop.capability", "evalloop.judge", "urllib", "http", "socket"))}


# -- A3: the worked example and the domain scenario ------------------------------------------------


@pytest.mark.parametrize("text", ["₹1,50,000", "150000", "1.5 lakh", "Rs 1.5L", "INR 1,50,000", "Rs. 150000"])
def test_indian_amounts_all_normalise_to_150000(text: str) -> None:
    """A3's worked example (A:105): "₹1,50,000", "150000", "Rs 1.5L" and "1.5 lakh" all become 150000."""
    assert normalise_answer(text) == "150000"
    assert normalise_amount(text) == 150000


def test_crore_and_durations_and_dates() -> None:
    """A:108: lakh/crore, "Rs"/"₹"/"INR", DD/MM/YYYY vs ISO dates, and "5 yrs"/"five years"."""
    assert normalise_answer("₹2 crore") == "20000000"
    assert normalise_answer("5 yrs") == normalise_answer("five years") == "5 years"
    assert normalise_date("05/03/2024") == normalise_date("2024-03-05") == normalise_date("5 March 2024") == "2024-03-05"
    assert normalise_date("31/02/2024") is None  # not a date, not silently rolled over


def test_ifsc_is_matched_exactly_and_never_normalised() -> None:
    """A3's domain scenario: one wrong character routes money to the wrong branch. A:117's audit:
    an amount normaliser stripped leading zeros and passed the 12-character HDFC00001234."""
    assert grade_answer("HDFC0001234", ["HDFC0001234"], identifier=IdentifierKind.ifsc).verdict is Verdict.passed
    twelve = grade_answer("HDFC00001234", ["HDFC0001234"], identifier=IdentifierKind.ifsc)
    assert twelve.verdict is Verdict.failed and "not a valid IFSC" in twelve.detail
    one_off = grade_answer("HDFC0001235", ["HDFC0001234"], identifier=IdentifierKind.ifsc)
    assert one_off.verdict is Verdict.failed and "never normalised" in one_off.detail
    assert grade_answer("hdfc0001234", ["HDFC0001234"], identifier=IdentifierKind.ifsc).verdict is Verdict.failed


def test_a_near_miss_amount_fails_where_a_judge_passed_it() -> None:
    """A:123: the judge accepted "₹4.5 lakh" for a gold 500000; the normaliser's honest number shipped."""
    assert grade_answer("₹5 lakh", ["500000"]).verdict is Verdict.passed
    assert grade_answer("₹4.5 lakh", ["500000"]).verdict is Verdict.failed


def test_aliases_are_listed_per_item_not_loosened() -> None:
    """A:110: "If 'Bengaluru' and 'Bangalore' are both right, list both as accepted answers."""
    assert grade_answer("Bangalore", ["Bengaluru", "Bangalore"]).verdict is Verdict.passed
    assert grade_answer("Bangalore", ["Bengaluru"]).verdict is Verdict.failed


def test_token_f1_uses_a3s_threshold_with_its_edge_included() -> None:
    """A:111: "fix the threshold (F1 ≥ 0.8)"; a bound includes its edge (EL-015)."""
    assert token_f1("the reserve bank of india", "reserve bank of india") == pytest.approx(8 / 9)
    passed = grade_answer("the reserve bank of india", ["reserve bank of india"], multi_word=True)
    assert passed.verdict is Verdict.passed and "0.8" in passed.detail and passed.f1 is not None
    s = DeterministicSettings("^x$", 8 / 9, Decimal(1), 0.9)
    assert grade_answer("the reserve bank of india", ["reserve bank of india"], multi_word=True, settings=s).verdict is Verdict.passed
    assert grade_answer("a central bank", ["reserve bank of india"], multi_word=True).verdict is Verdict.failed


def test_gstin_layout_and_checksum() -> None:
    """A:193: "80% of wrong GSTINs failed the GSTIN checksum"."""
    assert check_identifier("27AAPFU0939F1ZV", IdentifierKind.gstin) == (True, "")
    ok, why = check_identifier("27AAPFU0939F1ZW", IdentifierKind.gstin)
    assert not ok and "checksum" in why
    assert not check_identifier("27AAPFU0939F1Z", IdentifierKind.gstin)[0]  # 14 characters
    assert check_identifier("ABCDE1234F", IdentifierKind.pan)[0] and not check_identifier("560034X", IdentifierKind.pin)[0]


# -- A5: schema, then field by field ---------------------------------------------------------------

INVOICE_SCHEMA = {
    "type": "object",
    "required": ["gstin", "total", "invoice_date"],
    "properties": {"gstin": {"type": "string"}, "total": {"type": ["string", "number"]}, "invoice_date": {"type": "string"}},
}
CONTRACT = (
    FieldSpec("gstin", FieldKind.identifier, identifier=IdentifierKind.gstin, must_be_right=True),
    FieldSpec("total", FieldKind.amount),
    FieldSpec("invoice_date", FieldKind.date),
    FieldSpec("supplier", FieldKind.name),
    FieldSpec("tax_type", FieldKind.enum),
)
REFERENCE = {"gstin": "27AAPFU0939F1ZV", "total": "118000", "invoice_date": "2024-03-05",
             "supplier": "Surat Textiles Private Limited", "tax_type": "IGST"}


def test_schema_violations_are_all_reported() -> None:
    problems = validate_schema({"gstin": 5, "total": "1"}, INVOICE_SCHEMA)
    assert problems == ["$.invoice_date: required, missing", "$.gstin: expected string, got int"]


def test_each_field_gets_its_comparator() -> None:
    """A:183: identifiers exact plus checksum, amounts within ₹1, dates to ISO, names token-F1 ≥ 0.9, enums exact."""
    output = {"gstin": "27AAPFU0939F1ZV", "total": "₹1,18,000.50", "invoice_date": "05/03/2024",
              "supplier": "Surat Textiles Private Limited", "tax_type": "IGST"}
    grade = grade_record(output, REFERENCE, CONTRACT, schema=INVOICE_SCHEMA)
    assert grade.verdict is Verdict.passed, grade
    wrong = grade_record({**output, "total": "₹1,18,002", "tax_type": "CGST+SGST"}, REFERENCE, CONTRACT)
    assert {f.name: f.status for f in wrong.fields}["total"] is FieldStatus.wrong
    assert {f.name: f.status for f in wrong.fields}["tax_type"] is FieldStatus.wrong


def test_blank_is_kept_apart_from_wrong_and_must_be_right_gates() -> None:
    """A:184: "A blank GSTIN goes to human review. A wrong one goes into the ledger." A:186: must-be-right fields gate."""
    blank = grade_record({**REFERENCE, "gstin": ""}, REFERENCE, CONTRACT)
    wrong = grade_record({**REFERENCE, "gstin": "27AAPFU0939F1ZW"}, REFERENCE, CONTRACT)
    assert blank.fields[0].status is FieldStatus.blank and wrong.fields[0].status is FieldStatus.wrong
    assert blank.must_be_right_failed == wrong.must_be_right_failed == ("gstin",)


def test_unparseable_output_is_a_formatting_failure_not_a_wrong_value() -> None:
    """A:182: "A parse failure is a formatting bug, and a wrong value is a reasoning bug."""
    grade = grade_record("{not json", REFERENCE, CONTRACT)
    assert not grade.parsed and grade.fields == () and grade.verdict is Verdict.failed


def test_list_fields_are_aligned_by_content_not_position() -> None:
    """A:197: listed oldest first against gold newest first, position-by-position scored 48%; aligned, 86%."""
    jobs = FieldSpec("experience", FieldKind.list, item_fields=(
        FieldSpec("company", FieldKind.name), FieldSpec("start", FieldKind.date)))
    gold = {"experience": [{"company": "Infosys", "start": "2021-01-04"}, {"company": "Wipro", "start": "2018-06-01"}]}
    reversed_order = {"experience": list(reversed(gold["experience"]))}
    assert grade_record(reversed_order, gold, [jobs]).verdict is Verdict.passed
    off = {"experience": [{"company": "Wipro", "start": "2018-06-02"}, {"company": "Infosys", "start": "2021-01-04"}]}
    (field,) = grade_record(off, gold, [jobs]).fields
    assert field.status is FieldStatus.wrong and "item 2.start" in field.detail


def test_per_field_accuracy_shows_what_the_whole_object_hides() -> None:
    """A5's worked example shape: object-level hides the one field that is often wrong. C1 on each."""
    good = dict(REFERENCE)
    bad_gstin = {**REFERENCE, "gstin": "27AAPFU0939F1ZW"}
    grades = [grade_record(good, REFERENCE, CONTRACT) for _ in range(7)] + [grade_record(bad_gstin, REFERENCE, CONTRACT) for _ in range(3)]
    summary = summarize_records(grades)
    fields = {f.name: f for f in summary.fields}
    assert fields["gstin"].correct == 7 and fields["gstin"].wrong == 3
    assert fields["total"].correct == 10 and fields["total"].accuracy is not None and fields["total"].accuracy.upper == 1.0
    assert summary.whole_object is not None and summary.whole_object.estimate == 0.7


# -- the cascade hook ------------------------------------------------------------------------------


def test_free_text_crosses_the_boundary_and_a_fact_never_does() -> None:
    seen: list[Handoff] = []

    def judge(handoff: Handoff) -> Verdict | None:
        seen.append(handoff)
        return Verdict.passed

    notes = FieldSpec("notes", FieldKind.text)
    graded = grade_record({"notes": "Delivered late, damaged box"}, {"notes": "box arrived damaged and late"}, [notes], next_rung=judge)
    assert graded.fields[0].status is FieldStatus.correct and seen and seen[0].field == "notes"
    undecided = grade_record({"notes": "Delivered late"}, {"notes": "arrived damaged"}, [notes])
    assert undecided.fields[0].status is FieldStatus.inconclusive and undecided.verdict is Verdict.inconclusive
    with pytest.raises(CascadeRefused, match="A:127"):
        hand_off(Handoff("total", FieldKind.amount, "₹4.5 lakh", "500000", "near miss"), judge)


# -- reachable from a spec file --------------------------------------------------------------------


def test_a_qa_spec_grades_each_item_and_reports_the_wilson_interval(tmp_path: Path) -> None:
    spec = tmp_path / "facts.eval.json"
    spec.write_text(json.dumps({"kind": "qa", "items": [
        {"question": "sum insured on HX-2291?", "output": "₹5 lakh", "accepted": ["500000"]},
        {"question": "IFSC for Koramangala?", "output": "HDFC00001234", "accepted": ["HDFC0001234"], "identifier": "ifsc"},
        {"question": "city?", "output": "Bangalore", "accepted": ["Bengaluru", "Bangalore"]},
    ]}), encoding="utf-8")
    result = grade_spec_file(spec)
    assert result.situation == "qa_answer" and result.outcome == "problem"
    assert [c.verdict for c in result.cases[:3]] == ["passed", "failed", "passed"]
    assert "Wilson" in result.cases[3].detail and "2/3" in result.cases[3].detail


def test_an_extraction_spec_reports_schema_fields_and_the_whole_object(tmp_path: Path) -> None:
    spec = tmp_path / "invoices.eval.json"
    spec.write_text(json.dumps({
        "kind": "extraction", "schema": INVOICE_SCHEMA,
        "fields": [{"name": "gstin", "kind": "identifier", "identifier": "gstin", "must_be_right": True},
                   {"name": "total", "kind": "amount"}, {"name": "invoice_date", "kind": "date"}],
        "items": [{"output": {**REFERENCE, "invoice_date": "05/03/2024"}, "reference": REFERENCE},
                  {"output": json.dumps({**REFERENCE, "gstin": ""}), "reference": REFERENCE}],
    }), encoding="utf-8")
    result = grade_spec_file(spec)
    names = {c.name: c for c in result.cases}
    assert result.situation == "structured_extraction" and result.outcome == "problem"
    assert names["schema validity"].verdict == "passed"
    assert names["gstin (must be right)"].verdict == "failed" and "1 blank" in names["gstin (must be right)"].detail
    assert names["total"].verdict == "passed" and names["invoice_date"].verdict == "passed"
    assert "50% of objects" in names["whole object"].detail
