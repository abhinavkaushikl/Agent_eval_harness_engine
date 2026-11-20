"""Is a change real, or inside the noise? C3's comparison rule, and its item classes (T28).

C:107: "Compare configs on means of k runs. Only call a difference real if it's larger than about
2× the run-to-run SD *and* the paired CI (B1) agrees." :func:`judge_delta` is that sentence. It
never calls a change an improvement on one leg: a delta past the band with no paired CI is
``unconfirmed``, and one whose paired CI straddles zero is ``disputed``. Neither is a win.

The numbers are the corpus's
----------------------------
* **k.** C:103, "Run k = 5 for decisions and k = 3 for daily iteration." ``runs_required``
  defaults to 5; pass :data:`RUNS_FOR_ITERATION` for a daily check. Below it the verdict is
  ``not_enough_runs``, whatever the delta: C:114's "+4 points" was one run against one run.
* **2× SD.** C:107, and C:119's "a regression has to exceed the 2-SD band before anyone is paged."

Interpretations, flagged
------------------------
* **Which SD.** C:107 says "the run-to-run SD" and two configs have one each (C:114: 1.8 and 1.6).
  The band uses the **larger**, so a noisy candidate cannot borrow a quiet baseline's band.
* **"Agrees".** The paired CI agrees when it lies wholly on the delta's side of zero. One that
  touches or crosses zero does not.

C:106's item classes are :func:`classify_items`: "Classify items by pass count (always, sometimes,
never). The 'sometimes' items are where the noise lives and where the fixes are."
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from evalloop._compat import StrEnum
from evalloop.stats.power import NoiseFloor, noise_floor
from evalloop.stats.resample import BootstrapInterval

__all__ = [
    "RUNS_FOR_DECISION",
    "RUNS_FOR_ITERATION",
    "SD_MULTIPLE",
    "DeltaVerdict",
    "DeltaJudgement",
    "ItemStability",
    "classify_items",
    "judge_delta",
]

#: C:103, "Run k = 5 for decisions"; also C3_repeat_runs's ``requires: {runs: 5}``.
RUNS_FOR_DECISION = 5
#: C:103, "and k = 3 for daily iteration".
RUNS_FOR_ITERATION = 3
#: C:107, "larger than about 2× the run-to-run SD"; C:119, "the 2-SD band".
SD_MULTIPLE = 2.0


class DeltaVerdict(StrEnum):
    improvement = "improvement"
    regression = "regression"
    within_noise = "within_noise"
    unconfirmed = "unconfirmed"  # past the band, but no paired CI to agree (C:107 needs both)
    disputed = "disputed"  # past the band, but the paired CI does not agree
    not_enough_runs = "not_enough_runs"


@dataclass(frozen=True, slots=True)
class DeltaJudgement:
    """What a baseline-vs-candidate comparison may honestly say, and the figures behind it."""

    verdict: DeltaVerdict
    delta: float  # mean(candidate) - mean(baseline), in the scores' units
    band: float  # SD_MULTIPLE x the larger run-to-run SD; 0.0 when there are too few runs for one
    baseline: NoiseFloor | None
    candidate: NoiseFloor | None
    reason: str

    @property
    def is_real(self) -> bool:
        """Whether the change may be reported as real, in either direction."""
        return self.verdict in (DeltaVerdict.improvement, DeltaVerdict.regression)


def _floor(scores: Sequence[float]) -> NoiseFloor | None:
    return noise_floor(scores) if len(scores) >= 2 else None


def _mean(scores: Sequence[float]) -> float:
    return sum(scores) / len(scores)


def judge_delta(
    baseline: Sequence[float],
    candidate: Sequence[float],
    *,
    paired_ci: BootstrapInterval | None = None,
    runs_required: int = RUNS_FOR_DECISION,
    higher_is_better: bool = True,
) -> DeltaJudgement:
    """C:107: is ``candidate``'s mean over its runs really different from ``baseline``'s?

    ``baseline`` and ``candidate`` are one score per run of each config. ``paired_ci`` is B1's
    interval on candidate - baseline over items (:func:`evalloop.stats.paired_bootstrap_ci`), in
    the same units. ``higher_is_better=False`` is for a cost or an error rate.
    """
    if not baseline or not candidate:
        raise ValueError("each config needs at least one run's score")
    if runs_required < 1:
        raise ValueError(f"runs_required must be at least 1, got {runs_required}")
    delta = _mean(candidate) - _mean(baseline)
    base_floor, cand_floor = _floor(baseline), _floor(candidate)
    fewest = min(len(baseline), len(candidate))
    if fewest < runs_required or base_floor is None or cand_floor is None:
        return DeltaJudgement(
            DeltaVerdict.not_enough_runs, delta, 0.0, base_floor, cand_floor,
            f"{len(baseline)} baseline and {len(candidate)} candidate run(s); C3 needs k >= {max(runs_required, 2)} "
            f"of each before a {delta:+.4g} difference means anything (C:103)",
        )
    sd = max(base_floor.sd, cand_floor.sd)
    band = SD_MULTIPLE * sd
    if abs(delta) <= band:
        return DeltaJudgement(
            DeltaVerdict.within_noise, delta, band, base_floor, cand_floor,
            f"{delta:+.4g} is inside the noise: the band is {SD_MULTIPLE:g} x run-to-run SD {sd:.4g} = {band:.4g} (C:107)",
        )
    better = (delta > 0) == higher_is_better
    direction = DeltaVerdict.improvement if better else DeltaVerdict.regression
    if paired_ci is None:
        return DeltaJudgement(
            DeltaVerdict.unconfirmed, delta, band, base_floor, cand_floor,
            f"{delta:+.4g} is past the {band:.4g} band, but C:107 also needs the paired CI (B1) to agree, "
            f"and none was given; this is not yet a{'n' if better else ''} {direction.value}",
        )
    agrees = paired_ci.lower > 0 if delta > 0 else paired_ci.upper < 0
    ci = f"[{paired_ci.lower:.4g}, {paired_ci.upper:.4g}]"
    if not agrees:
        return DeltaJudgement(
            DeltaVerdict.disputed, delta, band, base_floor, cand_floor,
            f"{delta:+.4g} is past the {band:.4g} band, but the paired CI {ci} does not exclude zero on that side (C:107)",
        )
    return DeltaJudgement(
        direction, delta, band, base_floor, cand_floor,
        f"{delta:+.4g} is past the {band:.4g} band and the paired CI {ci} agrees (C:107): a real {direction.value}",
    )


@dataclass(frozen=True, slots=True)
class ItemStability:
    """C:106's three classes, each a sorted tuple of item ids."""

    always: tuple[str, ...]
    sometimes: tuple[str, ...]
    never: tuple[str, ...]


def classify_items(passes: Mapping[str, Sequence[bool]]) -> ItemStability:
    """C:106: each item by its pass count across runs. An item with no runs is left out."""
    always: list[str] = []
    sometimes: list[str] = []
    never: list[str] = []
    for item, runs in passes.items():
        if not runs:
            continue
        count = sum(1 for passed in runs if passed)
        (always if count == len(runs) else never if count == 0 else sometimes).append(item)
    return ItemStability(tuple(sorted(always)), tuple(sorted(sometimes)), tuple(sorted(never)))
