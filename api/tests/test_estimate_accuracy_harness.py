"""The accuracy harness itself: it must never report success without baselines (task 10.2)."""

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from tests.estimate_support import GOLDEN, StubPricingApi
from tools.estimate_accuracy import DEFAULT_SCENARIOS, Outcome, judge, run

TOL = Decimal(15)


def outcome(estimate: str | None, baseline: str | None) -> Outcome:
    return Outcome(
        "x",
        None if estimate is None else Decimal(estimate),
        None if baseline is None else Decimal(baseline),
    )


def test_within_tolerance_on_three_of_four_meets_the_target() -> None:
    outcomes = [
        outcome("100", "100"),
        outcome("114", "100"),
        outcome("86", "100"),
        outcome("200", "100"),
    ]
    assert judge(outcomes, TOL, 3) == 0


def test_two_of_four_misses_it() -> None:
    outcomes = [
        outcome("100", "100"),
        outcome("114", "100"),
        outcome("130", "100"),
        outcome("200", "100"),
    ]
    assert judge(outcomes, TOL, 3) == 1


def test_the_boundary_is_inclusive() -> None:
    assert judge([outcome("115", "100")] * 4, TOL, 3) == 0
    assert judge([outcome("115.1", "100")] * 4, TOL, 3) == 1


def test_a_missing_baseline_is_never_a_pass() -> None:
    outcomes = [outcome("100", "100")] * 3 + [outcome("100", None)]
    assert judge(outcomes, TOL, 3) == 3


def test_a_failed_estimate_counts_against_the_target() -> None:
    outcomes = [outcome("100", "100")] * 2 + [outcome(None, "100")] * 2
    assert judge(outcomes, TOL, 3) == 1


def test_the_shipped_scenarios_are_four_graphs_that_exist_and_are_pending() -> None:
    spec = json.loads(DEFAULT_SCENARIOS.read_text())
    assert len(spec["scenarios"]) == 4
    assert (spec["tolerance_percent"], spec["required_passing"]) == (15, 3)
    for scenario in spec["scenarios"]:
        assert (
            DEFAULT_SCENARIOS.parent / scenario["graph"]
        ).resolve().exists() or not GOLDEN.exists()
        assert scenario["baseline_monthly_usd"] is None  # placeholders: no baseline, no verdict


def test_running_the_shipped_scenarios_prices_all_four_and_reports_no_result(
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not GOLDEN.exists():
        pytest.skip("the worker's golden graphs are not mounted in this container")
    code = run(DEFAULT_SCENARIOS, StubPricingApi())
    out = capsys.readouterr().out
    assert code == 3
    assert out.count("pending (no baseline yet)") == 4
    assert "baselines missing: no result" in out


def test_with_baselines_it_compares_and_can_meet_the_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if not GOLDEN.exists():
        pytest.skip("the worker's golden graphs are not mounted in this container")
    spec = json.loads(DEFAULT_SCENARIOS.read_text())
    for scenario in spec["scenarios"]:
        scenario["graph"] = str((DEFAULT_SCENARIOS.parent / scenario["graph"]).resolve())
    # First run to learn the totals, then set baselines to those totals.
    (tmp_path / "s.json").write_text(json.dumps(spec))
    run(tmp_path / "s.json", StubPricingApi())
    totals = [
        Decimal(m.group(1))
        for line in capsys.readouterr().out.splitlines()
        if (m := re.search(r"estimate\s+\$([0-9.]+)", line))
    ]
    for scenario, total in zip(spec["scenarios"], totals, strict=True):
        scenario["baseline_monthly_usd"] = float(total)
    (tmp_path / "s.json").write_text(json.dumps(spec))
    assert run(tmp_path / "s.json", StubPricingApi()) == 0
