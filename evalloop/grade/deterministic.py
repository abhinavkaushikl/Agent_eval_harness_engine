"""Ladder rung 3: grade facts and structured fields with code, never a model (EL-208, T13).

Two records, ``A3_normalised_exact_match`` and ``A5_schema_field_scoring``. Both declare
``conflicts_with: [A4_judge_binary_criteria]``, and A3's anti-pattern is the temptation this module
is built against (A:127): "Switching to an LLM judge because exact match is 'too strict'. The fix is
a better normaliser. A judge adds leniency where you least want it: on numbers." Nothing here calls
a model. A case that feels like it needs one is a normalisation bug or a missing per-item
alternative.

A3: normalised exact match
--------------------------
:func:`normalise_answer` is A:108's list: case, whitespace, punctuation, Indian number formats
("₹1,50,000", "Rs 1.5L", "1.5 lakh" and "150000" are all ``150000``), "Rs"/"₹"/"INR", DD/MM/YYYY and
ISO dates, and "5 yrs"/"five years". :func:`grade_answer` takes the **accepted answers per item**
(A:110, "Use alias lists, not a looser normaliser"), and a multi-word answer is token-F1 against
A3's ``min_token_f1``.

**Identifiers are never normalised** (A:109). IFSC, GSTIN, PAN and PIN codes are matched exactly
(surrounding whitespace aside) and their format is checked: IFSC against A3's ``ifsc_pattern``, a
GSTIN against its 15-character layout and checksum (A:193, "80% of wrong GSTINs failed the GSTIN
checksum"). The PAN, PIN and GSTIN layouts and the checksum are the identifiers' published
definitions, not methodology thresholds, so they live here rather than on a record. Flagged.

A5: schema validation + field-level scoring
-------------------------------------------
:func:`validate_schema` is a JSON Schema subset (``type``, ``properties``, ``required``, ``enum``,
``pattern``, ``items``) and reports every violation. :func:`grade_record` then scores each field with
A:183's comparator for its kind: identifiers exact plus format, amounts within A5's
``amount_tolerance`` (₹1), dates normalised to ISO, names token-F1 against ``min_name_token_f1``,
enums exact. Blank and wrong are kept apart (A:184); list fields are aligned to the reference by
content, not position (A:185); must-be-right fields gate by themselves (A:186). Alignment is optimal
for lists of up to :data:`_EXACT_ALIGN_MAX` items and greedy beyond that: an engineering limit, flagged.

The cascade hook
----------------
:func:`hand_off` is where a cheap check passes a case it cannot decide to a more expensive rung
(:class:`NextRung`). Only free ``text`` fields can reach it. A fact (identifier, amount, date,
number, enum or name) raises :class:`CascadeRefused` instead. With no rung configured, the case is
``inconclusive``.

Every grade reports C1's Wilson interval (both records' ``companion_checks: [C1_wilson_ci]``).
"""

from __future__ import annotations

import datetime as _dt
import itertools
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Protocol

from evalloop._compat import StrEnum
from evalloop.memory.case import Verdict
from evalloop.registry.loader import RECORDS_DIR, load_records
from evalloop.registry.schema import TechniqueRecord
from evalloop.stats.proportions import Interval, wilson_interval

__all__ = [
    "A3_ID",
    "A5_ID",
    "AnswerGrade",
    "CascadeRefused",
    "DeterministicSettings",
    "FACT_KINDS",
    "FieldGrade",
    "FieldKind",
    "FieldSpec",
    "FieldStatus",
    "FieldSummary",
    "Handoff",
    "IdentifierKind",
    "NextRung",
    "RecordGrade",
    "RecordsSummary",
    "check_identifier",
    "default_settings",
    "grade_answer",
    "grade_record",
    "hand_off",
    "normalise_amount",
    "normalise_answer",
    "normalise_date",
    "summarize_records",
    "token_f1",
    "validate_schema",
]

A3_ID = "A3_normalised_exact_match"
A5_ID = "A5_schema_field_scoring"


# -- the settings, read off the records (EL-015) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class DeterministicSettings:
    """A3's and A5's comparator settings, each from its record's ``parameters``."""

    ifsc_pattern: str
    min_token_f1: float
    amount_tolerance: Decimal
    min_name_token_f1: float

    @classmethod
    def from_records(cls, records: Sequence[TechniqueRecord]) -> DeterministicSettings:
        by_id = {r.id: r for r in records}

        def value(record_id: str, name: str) -> object:
            record = by_id.get(record_id)
            if record is None or record.parameters is None or name not in record.parameters:
                raise LookupError(f"{record_id} has no parameter {name!r}; EL-015 homes it there")
            return record.parameters[name].value

        date_format = value(A5_ID, "date_format")
        if date_format != "ISO":
            raise ValueError(f"A5's date_format is {date_format!r}; only ISO dates are implemented")
        return cls(
            ifsc_pattern=str(value(A3_ID, "ifsc_pattern")),
            min_token_f1=float(value(A3_ID, "min_token_f1")),  # type: ignore[arg-type]
            amount_tolerance=Decimal(str(value(A5_ID, "amount_tolerance"))),
            min_name_token_f1=float(value(A5_ID, "min_name_token_f1")),  # type: ignore[arg-type]
        )


@lru_cache(maxsize=1)
def default_settings() -> DeterministicSettings:
    """The settings from the shipped registry."""
    return DeterministicSettings.from_records(load_records(RECORDS_DIR))


# -- the normaliser (A:108) ------------------------------------------------------------------------

_CURRENCY = r"(?:₹|rs\.?|inr)"
_SCALE = {"lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "l": 100_000,
          "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000,
          "thousand": 1_000, "k": 1_000, "million": 1_000_000, "mn": 1_000_000}
_AMOUNT = re.compile(
    rf"^{_CURRENCY}?\s*(?P<num>\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?P<scale>{'|'.join(sorted(_SCALE, key=len, reverse=True))})?\.?\s*"
    rf"(?:{_CURRENCY})?$",
    re.IGNORECASE,
)
_AMOUNT_INLINE = re.compile(
    rf"(?<![\w.]){_CURRENCY}?\s*(\d[\d,]*(?:\.\d+)?)\s*({'|'.join(sorted(_SCALE, key=len, reverse=True))})?(?![\w])",
    re.IGNORECASE,
)
_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90})
_DURATION_UNITS = {"yr": "years", "yrs": "years", "year": "years", "years": "years",
                   "mo": "months", "mos": "months", "month": "months", "months": "months",
                   "wk": "weeks", "wks": "weeks", "week": "weeks", "weeks": "weeks",
                   "day": "days", "days": "days"}
_DURATION = re.compile(
    rf"^(?P<n>\d+(?:\.\d+)?|{'|'.join(_WORDS)})\s*(?P<unit>{'|'.join(sorted(_DURATION_UNITS, key=len, reverse=True))})\.?$",
    re.IGNORECASE,
)
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], start=1)}
_MONTHS.update({name[:3]: i for name, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9


def _canonical(number: Decimal) -> str:
    text = format(number.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def normalise_amount(text: str) -> Decimal | None:
    """An amount in any Indian format as a number: "₹1,50,000", "Rs 1.5L" and "1.5 lakh" are 150000."""
    match = _AMOUNT.match(unicodedata.normalize("NFKC", text).strip())
    if match is None:
        return None
    try:
        number = Decimal(match.group("num").replace(",", ""))
    except InvalidOperation:
        return None
    scale = match.group("scale")
    return number * _SCALE[scale.lower()] if scale else number


def normalise_date(text: str) -> str | None:
    """A date as ISO ``YYYY-MM-DD``. Numeric dates are read day first (DD/MM/YYYY), as in India."""
    t = text.strip().lower().replace(",", " ")
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", t)
    parts: tuple[int, int, int] | None = None
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t):
        parts = (int(m[1]), int(m[2]), int(m[3]))
    elif m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", t):
        parts = (int(m[3]), int(m[2]), int(m[1]))
    elif m := re.fullmatch(r"(\d{1,2})\s+([a-z]+)\.?\s+(\d{4})", t):
        month = _MONTHS.get(m[2])
        parts = (int(m[3]), month, int(m[1])) if month else None
    elif m := re.fullmatch(r"([a-z]+)\.?\s+(\d{1,2})\s+(\d{4})", t):
        month = _MONTHS.get(m[1])
        parts = (int(m[3]), month, int(m[2])) if month else None
    if parts is None:
        return None
    try:
        return _dt.date(*parts).isoformat()
    except ValueError:
        return None


def normalise_answer(text: str) -> str:
    """A short factual answer in canonical form: amounts, dates and durations first, then case,
    whitespace and punctuation. Never use it on an identifier (:func:`check_identifier`)."""
    flat = " ".join(unicodedata.normalize("NFKC", text).split())
    amount = normalise_amount(flat)
    if amount is not None:
        return _canonical(amount)
    date = normalise_date(flat)
    if date is not None:
        return date
    if m := _DURATION.match(flat):
        n = m["n"].lower()
        count = _WORDS[n] if n in _WORDS else Decimal(n)
        return f"{_canonical(Decimal(count))} {_DURATION_UNITS[m['unit'].lower()]}"

    def inline(match: re.Match[str]) -> str:
        number = Decimal(match.group(1).replace(",", ""))
        scale = match.group(2)
        return _canonical(number * _SCALE[scale.lower()] if scale else number)

    flat = _AMOUNT_INLINE.sub(inline, flat.lower())
    flat = re.sub(r"[^\w\s.]", " ", flat)
    flat = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", flat)
    return " ".join(flat.split())


def _tokens(text: str) -> list[str]:
    return normalise_answer(text).split()


def token_f1(output: str, reference: str) -> float:
    """SQuAD-style token F1 over normalised tokens."""
    got, want = _tokens(output), _tokens(reference)
    if not got and not want:
        return 1.0
    common = sum((Counter(got) & Counter(want)).values())
    if common == 0:
        return 0.0
    precision, recall = common / len(got), common / len(want)
    return 2 * precision * recall / (precision + recall)


# -- identifiers (A:109): exact, plus format or checksum -------------------------------------------


class IdentifierKind(StrEnum):
    ifsc = "ifsc"
    gstin = "gstin"
    pan = "pan"
    pin = "pin"


#: Published layouts (not methodology thresholds); IFSC's comes from A3's ``ifsc_pattern``.
_LAYOUTS = {
    IdentifierKind.gstin: re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"),
    IdentifierKind.pan: re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$"),
    IdentifierKind.pin: re.compile(r"^[1-9][0-9]{5}$"),
}
_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _gstin_checksum_ok(gstin: str) -> bool:
    total = 0
    for i, char in enumerate(gstin[:14]):
        product = _GSTIN_CHARS.index(char) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return gstin[14] == _GSTIN_CHARS[(36 - total % 36) % 36]


def check_identifier(
    value: str,
    kind: IdentifierKind | None = None,
    *,
    pattern: str | None = None,
    settings: DeterministicSettings | None = None,
) -> tuple[bool, str]:
    """Whether ``value`` is a well-formed identifier, and why not. The value is never normalised."""
    text = value.strip()
    if kind is IdentifierKind.ifsc:
        regex = re.compile((settings or default_settings()).ifsc_pattern)
        if not regex.match(text):
            return False, f"{text!r} is not a valid IFSC (A3's pattern {regex.pattern})"
    elif kind is not None:
        if not _LAYOUTS[kind].match(text):
            return False, f"{text!r} does not have the {kind.value.upper()} layout"
        if kind is IdentifierKind.gstin and not _gstin_checksum_ok(text):
            return False, f"{text!r} fails the GSTIN checksum"
    if pattern is not None and not re.fullmatch(pattern, text):
        return False, f"{text!r} does not match the declared pattern {pattern}"
    return True, ""


# -- A3: one answer against the accepted answers for its item --------------------------------------


@dataclass(frozen=True, slots=True)
class AnswerGrade:
    verdict: Verdict
    method: str  # "identifier" | "normalised_exact" | "token_f1"
    detail: str
    f1: float | None = None


def grade_answer(
    output: str,
    accepted: Sequence[str],
    *,
    identifier: IdentifierKind | None = None,
    pattern: str | None = None,
    multi_word: bool = False,
    settings: DeterministicSettings | None = None,
) -> AnswerGrade:
    """A3: ``output`` against this item's ``accepted`` answers (aliases listed per item, A:110)."""
    if not accepted:
        raise ValueError("an item needs at least one accepted answer")
    s = settings or default_settings()
    if identifier is not None or pattern is not None:
        ok, why = check_identifier(output, identifier, pattern=pattern, settings=s)
        if not ok:
            return AnswerGrade(Verdict.failed, "identifier", why)
        if output.strip() in [a.strip() for a in accepted]:
            return AnswerGrade(Verdict.passed, "identifier", "exact match on a well-formed identifier")
        return AnswerGrade(Verdict.failed, "identifier",
                           f"{output.strip()!r} is well-formed but not the accepted identifier (exact match, never normalised)")
    got = normalise_answer(output)
    for answer in accepted:
        if got == normalise_answer(answer):
            return AnswerGrade(Verdict.passed, "normalised_exact", f"normalises to {got!r}, as {answer!r} does")
    if not multi_word:
        wanted = ", ".join(repr(normalise_answer(a)) for a in accepted)
        return AnswerGrade(Verdict.failed, "normalised_exact", f"normalises to {got!r}; accepted: {wanted}")
    best = max(token_f1(output, a) for a in accepted)
    verdict = Verdict.passed if best >= s.min_token_f1 else Verdict.failed
    return AnswerGrade(verdict, "token_f1", f"token-F1 {best:.3f} against A3's threshold {s.min_token_f1} (A:111)", best)


# -- A5: schema validation (a JSON Schema subset) --------------------------------------------------

_JSON_TYPES: Mapping[str, tuple[type, ...]] = {
    "object": (dict,), "array": (list,), "string": (str,), "boolean": (bool,), "null": (type(None),),
    "number": (int, float), "integer": (int,),
}


def validate_schema(value: object, schema: Mapping[str, object], path: str = "$") -> list[str]:
    """Every way ``value`` breaks ``schema``: type, properties, required, enum, pattern, items."""
    problems: list[str] = []
    wanted = schema.get("type")
    if wanted is not None:
        names = [wanted] if isinstance(wanted, str) else list(wanted) if isinstance(wanted, list) else []
        ok = any(
            isinstance(value, _JSON_TYPES.get(str(n), ()))
            and not (isinstance(value, bool) and n in ("number", "integer"))
            for n in names
        )
        if not ok:
            return [f"{path}: expected {' or '.join(map(str, names))}, got {type(value).__name__}"]
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str) and isinstance(schema.get("pattern"), str) and not re.search(str(schema["pattern"]), value):
        problems.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, dict):
        required = schema.get("required")
        for name in required if isinstance(required, list) else []:
            if name not in value:
                problems.append(f"{path}.{name}: required, missing")
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for name, sub in properties.items():
                if name in value and isinstance(sub, dict):
                    problems.extend(validate_schema(value[name], sub, f"{path}.{name}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            problems.extend(validate_schema(item, schema["items"], f"{path}[{i}]"))  # type: ignore[arg-type]
    return problems


# -- A5: field-level scoring ------------------------------------------------------------------------


class FieldKind(StrEnum):
    identifier = "identifier"
    amount = "amount"
    date = "date"
    name = "name"
    enum = "enum"
    number = "number"
    text = "text"  # free prose: no deterministic comparator, so the cascade decides
    list = "list"


#: Kinds that are facts: A:127 forbids handing them to a judge.
FACT_KINDS = frozenset({FieldKind.identifier, FieldKind.amount, FieldKind.date, FieldKind.name,
                        FieldKind.enum, FieldKind.number})


class FieldStatus(StrEnum):
    correct = "correct"
    wrong = "wrong"
    blank = "blank"
    inconclusive = "inconclusive"


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One field of the contract: its comparator kind, and whether it gates by itself (A:186)."""

    name: str
    kind: FieldKind
    identifier: IdentifierKind | None = None
    pattern: str | None = None
    must_be_right: bool = False
    item_fields: tuple[FieldSpec, ...] = ()  # kind list: the fields of each item

    def __post_init__(self) -> None:
        if self.kind is FieldKind.list and not self.item_fields:
            raise ValueError(f"list field {self.name!r} needs item_fields to align items by content")
        if self.kind is not FieldKind.identifier and (self.identifier is not None):
            raise ValueError(f"field {self.name!r}: identifier is for kind identifier")


@dataclass(frozen=True, slots=True)
class FieldGrade:
    name: str
    status: FieldStatus
    detail: str


@dataclass(frozen=True, slots=True)
class RecordGrade:
    """One extracted object: schema validity apart from field values (A:182), field by field."""

    parsed: bool
    schema_errors: tuple[str, ...]
    fields: tuple[FieldGrade, ...]
    must_be_right_failed: tuple[str, ...]

    @property
    def verdict(self) -> Verdict:
        if not self.parsed or self.schema_errors or any(
            f.status in (FieldStatus.wrong, FieldStatus.blank) for f in self.fields
        ):
            return Verdict.failed
        if any(f.status is FieldStatus.inconclusive for f in self.fields):
            return Verdict.inconclusive
        return Verdict.passed


@dataclass(frozen=True, slots=True)
class Handoff:
    """A case the cheap rung could not decide, as the next rung receives it."""

    field: str
    kind: FieldKind
    output: str
    reference: str
    reason: str


class NextRung(Protocol):
    """A more expensive rung. Returns its verdict, or None when it cannot decide either."""

    def __call__(self, handoff: Handoff) -> Verdict | None: ...


class CascadeRefused(ValueError):
    """A fact was about to be handed to a judge (A:127)."""


def hand_off(handoff: Handoff, next_rung: NextRung | None) -> tuple[Verdict, str]:
    """The cascade boundary: only free text crosses it; a fact raises :class:`CascadeRefused`."""
    if handoff.kind in FACT_KINDS:
        raise CascadeRefused(
            f"{handoff.field} is a {handoff.kind.value}: A:127, 'A judge adds leniency where you least want it: "
            "on numbers.' Fix the normaliser or list the alternative for the item"
        )
    if next_rung is None:
        return Verdict.inconclusive, f"{handoff.reason}; no higher rung is configured"
    verdict = next_rung(handoff)
    if verdict is None:
        return Verdict.inconclusive, f"{handoff.reason}; the next rung could not decide either"
    return verdict, f"decided by the next rung ({handoff.reason})"


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == []


def _compare(spec: FieldSpec, output: object, reference: object, s: DeterministicSettings,
             next_rung: NextRung | None) -> FieldGrade:
    if _blank(output):
        if _blank(reference):
            return FieldGrade(spec.name, FieldStatus.correct, "blank, as the reference is")
        return FieldGrade(spec.name, FieldStatus.blank, "blank; the reference has a value (A:184: blank is not wrong)")
    if _blank(reference):
        return FieldGrade(spec.name, FieldStatus.wrong, f"{output!r} where the reference is blank")
    if spec.kind is FieldKind.list:
        return _compare_list(spec, output, reference, s, next_rung)
    got, want = str(output), str(reference)
    ok: bool
    why: str
    if spec.kind is FieldKind.identifier:
        valid, why = check_identifier(got, spec.identifier, pattern=spec.pattern, settings=s)
        ok = valid and got.strip() == want.strip()
        why = why or ("exact match" if ok else f"{got.strip()!r} is not {want.strip()!r} (exact, never normalised)")
    elif spec.kind is FieldKind.amount:
        a, b = normalise_amount(got), normalise_amount(want)
        if a is None or b is None:
            return FieldGrade(spec.name, FieldStatus.wrong, f"{got!r} is not an amount" if a is None else f"reference {want!r} is not an amount")
        ok = abs(a - b) <= s.amount_tolerance
        why = f"{_canonical(a)} vs {_canonical(b)}, within ₹{s.amount_tolerance}: {ok} (A:183)"
    elif spec.kind is FieldKind.date:
        a_d, b_d = normalise_date(got), normalise_date(want)
        ok = a_d is not None and a_d == b_d
        why = f"{a_d or got!r} vs {b_d or want!r} as ISO dates"
    elif spec.kind is FieldKind.name:
        f1 = token_f1(got, want)
        ok = f1 >= s.min_name_token_f1
        why = f"token-F1 {f1:.3f} against A5's {s.min_name_token_f1} (A:183)"
    elif spec.kind is FieldKind.enum:
        ok = got.strip() == want.strip()
        why = "exact match" if ok else f"{got.strip()!r} is not {want.strip()!r}"
    elif spec.kind is FieldKind.number:
        try:
            ok = Decimal(got.replace(",", "")) == Decimal(want.replace(",", ""))
        except InvalidOperation:
            ok = False
        why = f"{got!r} vs {want!r} as numbers"
    else:
        if normalise_answer(got) == normalise_answer(want):
            return FieldGrade(spec.name, FieldStatus.correct, "the same text once normalised")
        verdict, why = hand_off(Handoff(spec.name, spec.kind, got, want, "free text differs from the reference"), next_rung)
        status = {Verdict.passed: FieldStatus.correct, Verdict.failed: FieldStatus.wrong}.get(verdict, FieldStatus.inconclusive)
        return FieldGrade(spec.name, status, why)
    return FieldGrade(spec.name, FieldStatus.correct if ok else FieldStatus.wrong, why)


#: Lists up to this length are aligned optimally (every pairing tried); longer ones greedily. An
#: engineering limit on the search (8! = 40,320 pairings), not a methodology number.
_EXACT_ALIGN_MAX = 8


def _compare_list(spec: FieldSpec, output: object, reference: object, s: DeterministicSettings,
                  next_rung: NextRung | None) -> FieldGrade:
    if not isinstance(output, list) or not isinstance(reference, list):
        return FieldGrade(spec.name, FieldStatus.wrong, "expected a list on both sides")

    def score(o: object, r: object) -> tuple[int, list[FieldGrade]]:
        if not isinstance(o, dict) or not isinstance(r, dict):
            return 0, [FieldGrade(spec.name, FieldStatus.wrong, "list items must be objects")]
        grades = [_compare(sub, o.get(sub.name), r.get(sub.name), s, next_rung) for sub in spec.item_fields]
        return sum(g.status is FieldStatus.correct for g in grades), grades

    table = [[score(o, r)[0] for r in reference] for o in output]
    rows, cols = range(len(output)), range(len(reference))
    pairs: list[tuple[int, int]]
    if min(len(output), len(reference)) <= _EXACT_ALIGN_MAX and max(len(output), len(reference)) <= _EXACT_ALIGN_MAX:
        best: tuple[int, list[tuple[int, int]]] = (-1, [])
        small, large = (rows, cols) if len(output) <= len(reference) else (cols, rows)
        for perm in itertools.permutations(large, len(small)):
            cand = [(a, b) if len(output) <= len(reference) else (b, a) for a, b in zip(small, perm)]
            total = sum(table[o][r] for o, r in cand)
            if total > best[0]:
                best = (total, cand)
        pairs = best[1]
    else:
        ranked = sorted(((table[o][r], o, r) for o in rows for r in cols), reverse=True)
        used_o: set[int] = set()
        used_r: set[int] = set()
        pairs = []
        for _, o, r in ranked:
            if o not in used_o and r not in used_r:
                pairs.append((o, r))
                used_o.add(o)
                used_r.add(r)
    problems: list[str] = []
    undecided = False
    for o, r in sorted(pairs, key=lambda p: p[1]):
        for g in score(output[o], reference[r])[1]:
            if g.status is FieldStatus.inconclusive:
                undecided = True
            elif g.status is not FieldStatus.correct:
                problems.append(f"item {r + 1}.{g.name}: {g.detail}")
    if len(output) != len(reference):
        problems.append(f"{len(output)} item(s) where the reference has {len(reference)}")
    if problems:
        return FieldGrade(spec.name, FieldStatus.wrong, "aligned by content: " + "; ".join(problems))
    if undecided:
        return FieldGrade(spec.name, FieldStatus.inconclusive, "aligned by content; a free-text sub-field is undecided")
    return FieldGrade(spec.name, FieldStatus.correct, f"all {len(reference)} item(s) match, aligned by content")


def grade_record(
    output: object,
    reference: Mapping[str, object],
    contract: Sequence[FieldSpec],
    *,
    schema: Mapping[str, object] | None = None,
    settings: DeterministicSettings | None = None,
    next_rung: NextRung | None = None,
) -> RecordGrade:
    """A5: validate ``output`` (an object, or JSON text) against ``schema``, then score each field."""
    s = settings or default_settings()
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError as exc:
            return RecordGrade(False, (f"not JSON: {exc}",), (), ())
    if not isinstance(output, dict):
        return RecordGrade(False, (f"expected a JSON object, got {type(output).__name__}",), (), ())
    errors = tuple(validate_schema(output, schema)) if schema is not None else ()
    grades = tuple(_compare(spec, output.get(spec.name), reference.get(spec.name), s, next_rung) for spec in contract)
    gate = tuple(spec.name for spec, g in zip(contract, grades)
                 if spec.must_be_right and g.status in (FieldStatus.wrong, FieldStatus.blank))
    return RecordGrade(True, errors, grades, gate)


@dataclass(frozen=True, slots=True)
class FieldSummary:
    """Per-field accuracy over many records, with C1's Wilson interval, and blank kept apart."""

    name: str
    n: int
    correct: int
    wrong: int
    blank: int
    inconclusive: int
    accuracy: Interval | None  # over the decided records; None when none were decided


@dataclass(frozen=True, slots=True)
class RecordsSummary:
    records: int
    schema_valid: Interval | None
    whole_object: Interval | None  # A5's anti-pattern, shown beside the per-field numbers
    fields: tuple[FieldSummary, ...] = field(default=())


def summarize_records(grades: Sequence[RecordGrade]) -> RecordsSummary:
    n = len(grades)
    valid = sum(g.parsed and not g.schema_errors for g in grades)
    whole = sum(g.verdict is Verdict.passed for g in grades)
    names: list[str] = []
    for g in grades:
        for f in g.fields:
            if f.name not in names:
                names.append(f.name)
    summaries: list[FieldSummary] = []
    for name in names:
        statuses = [f.status for g in grades for f in g.fields if f.name == name]
        counts = Counter(statuses)
        decided = counts[FieldStatus.correct] + counts[FieldStatus.wrong] + counts[FieldStatus.blank]
        summaries.append(FieldSummary(
            name, len(statuses), counts[FieldStatus.correct], counts[FieldStatus.wrong], counts[FieldStatus.blank],
            counts[FieldStatus.inconclusive],
            wilson_interval(counts[FieldStatus.correct], decided) if decided else None,
        ))
    return RecordsSummary(
        n,
        wilson_interval(valid, n) if n else None,
        wilson_interval(whole, n) if n else None,
        tuple(summaries),
    )
