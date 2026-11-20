"""T28: a change inside the run-to-run noise is never reported as a win (C3, C:103-C:107).

The load-bearing proofs use C3's own figures: C:114's "+4 points" (one run against one run) is
not enough runs; v1's five runs (C:100, mean 77.3, SD 1.8) against a v2 averaging 77.9 ± 1.6 is
"a +0.6 difference inside the noise"; and a delta past the 2-SD band still needs the paired CI.
"""

from __future__ import annotations

import pytest

from evalloop.stats import paired_bootstrap_ci
from evalloop.stats.noise import (
    RUNS_FOR_ITERATION,
    DeltaVerdict,
    classify_items,
    judge_delta,
)
from evalloop.stats.proportions import IntervalMethod
from evalloop.stats.resample import BootstrapInterval

V1_RUNS = (76.1, 79.4, 77.8, 74.9, 78.2)  # C:100
V2_RUNS = (76.0, 79.5, 78.0, 76.6, 79.4)  # mean 77.9, SD 1.6: C:114's v2, per-run figures constructed


def _ci(lower: float, upper: float) -> BootstrapInterval:
    return BootstrapInterval((lower + upper) / 2, lower, upper, 0.95, IntervalMethod.percentile_bootstrap, 5000, 0, 300)


def test_one_run_against_one_run_is_not_a_result() -> None:
    # C:113-C:114: "v1 74.9%, v2 78.9%. '+4 points' was announced at the weekly review."
    judged = judge_delta([74.9], [78.9], paired_ci=_ci(1.0, 7.0))
    assert judged.verdict is DeltaVerdict.not_enough_runs and not judged.is_real
    assert "k >= 5" in judged.reason


def test_the_insurance_rollout_difference_is_inside_the_noise() -> None:
    judged = judge_delta(V1_RUNS, V2_RUNS)
    assert judged.verdict is DeltaVerdict.within_noise and not judged.is_real
    assert round(judged.delta, 1) == 0.6
    assert judged.baseline is not None and round(judged.baseline.sd, 1) == 1.8
    assert round(judged.band, 1) == 3.6  # 2 x the larger SD, v1's 1.8


def test_past_the_band_without_a_paired_ci_is_unconfirmed() -> None:
    judged = judge_delta(V1_RUNS, [r + 5 for r in V1_RUNS])
    assert judged.verdict is DeltaVerdict.unconfirmed and not judged.is_real
    assert "paired CI" in judged.reason


def test_past_the_band_with_a_straddling_ci_is_disputed() -> None:
    judged = judge_delta(V1_RUNS, [r + 5 for r in V1_RUNS], paired_ci=_ci(-0.5, 9.0))
    assert judged.verdict is DeltaVerdict.disputed and not judged.is_real


def test_both_legs_agreeing_is_a_real_improvement() -> None:
    judged = judge_delta(V1_RUNS, [r + 5 for r in V1_RUNS], paired_ci=_ci(2.0, 8.0))
    assert judged.verdict is DeltaVerdict.improvement and judged.is_real


def test_a_drop_is_a_regression_and_lower_can_be_better() -> None:
    worse = judge_delta(V1_RUNS, [r - 5 for r in V1_RUNS], paired_ci=_ci(-8.0, -2.0))
    assert worse.verdict is DeltaVerdict.regression
    cheaper = judge_delta(V1_RUNS, [r - 5 for r in V1_RUNS], paired_ci=_ci(-8.0, -2.0), higher_is_better=False)
    assert cheaper.verdict is DeltaVerdict.improvement


def test_daily_iteration_runs_three() -> None:
    # C:118: "84.1, 82.0 and 83.5, a 2.1-point spread"; C:103: k = 3 for daily iteration.
    nda = (84.1, 82.0, 83.5)
    assert judge_delta(nda, nda).verdict is DeltaVerdict.not_enough_runs  # a decision needs 5
    same = judge_delta(nda, (83.0, 84.0, 82.6), runs_required=RUNS_FOR_ITERATION)
    assert same.verdict is DeltaVerdict.within_noise


def test_a_real_paired_bootstrap_feeds_the_rule() -> None:
    base = [0.0] * 150 + [1.0] * 150
    cand = [1.0] * 300
    ci = paired_bootstrap_ci(base, cand, lambda xs: 100 * sum(xs) / len(xs), seed=7)
    judged = judge_delta(V1_RUNS, [r + 10 for r in V1_RUNS], paired_ci=ci)
    assert judged.verdict is DeltaVerdict.improvement


def test_items_are_classified_by_pass_count() -> None:
    stability = classify_items({"b": [True, False, True], "a": [True, True], "c": [False], "empty": []})
    assert stability.always == ("a",) and stability.sometimes == ("b",) and stability.never == ("c",)


def test_no_runs_is_refused() -> None:
    with pytest.raises(ValueError):
        judge_delta([], [1.0])
