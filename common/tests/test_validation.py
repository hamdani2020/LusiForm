"""The Terraform gate: a truth table over the four validators (task 4.4)."""

import inspect
import itertools
from typing import Any

import pytest

from lusiform_common.messages import ValidationFinished, parse_result
from lusiform_common.validation import (
    CHECKOV,
    TERRAFORM_FMT,
    TERRAFORM_VALIDATE,
    TFLINT,
    TOOLS,
    SeverityCounts,
    ToolResult,
    terraform_gate,
)

STATUSES = ("passed", "failed", "errored")


def result(tool: str, status: str, *, high: int = 0, medium: int = 0, low: int = 0) -> ToolResult:
    return ToolResult.model_validate(
        {
            "tool": tool,
            "tool_version": "1.0.0",
            "exit_code": 0 if status == "passed" else 1,
            "status": status,
            "severity_counts": {"HIGH": high, "MEDIUM": medium, "LOW": low},
            "summary": f"{tool} {status}",
        }
    )


def four(fmt: str, validate: str, tflint: str, checkov: str, **counts: int) -> list[ToolResult]:
    return [
        result(TERRAFORM_FMT, fmt),
        result(TERRAFORM_VALIDATE, validate),
        result(TFLINT, tflint),
        result(CHECKOV, checkov, **counts),
    ]


@pytest.mark.parametrize("combo", list(itertools.product(STATUSES, repeat=4)))
def test_the_gate_passes_only_when_all_four_passed(combo: tuple[str, str, str, str]) -> None:
    gate = terraform_gate(four(*combo))
    assert gate.passed is (combo == ("passed",) * 4)
    assert gate.passed == (not gate.reasons)


@pytest.mark.parametrize("which", range(4))
def test_one_errored_validator_fails_the_gate_closed(which: int) -> None:
    statuses = ["passed"] * 4
    statuses[which] = "errored"
    gate = terraform_gate(four(*statuses))
    assert not gate.passed
    assert any(f"{TOOLS[which]} errored" in r for r in gate.reasons)


def test_low_and_medium_findings_do_not_block() -> None:
    gate = terraform_gate(four("passed", "passed", "passed", "passed", medium=4, low=9))
    assert gate.passed


def test_a_high_checkov_finding_blocks_whatever_the_status_says() -> None:
    assert not terraform_gate(four("passed", "passed", "passed", "passed", high=1)).passed
    assert not terraform_gate(four("passed", "passed", "passed", "failed", high=1)).passed


def test_a_checkov_failure_without_a_high_finding_still_blocks() -> None:
    # Failed means something blocked; the gate does not second-guess it into a pass.
    assert not terraform_gate(four("passed", "passed", "passed", "failed")).passed


def test_a_passed_tool_that_counts_blocking_findings_is_inconsistent_and_blocks() -> None:
    results = [
        result(TERRAFORM_FMT, "passed", high=1),
        result(TERRAFORM_VALIDATE, "passed"),
        result(TFLINT, "passed"),
        result(CHECKOV, "passed"),
    ]
    gate = terraform_gate(results)
    assert not gate.passed
    assert any("passed but counts blocking findings" in r for r in gate.reasons)


@pytest.mark.parametrize("missing", TOOLS)
def test_a_missing_result_blocks(missing: str) -> None:
    results = [r for r in four("passed", "passed", "passed", "passed") if r.tool != missing]
    gate = terraform_gate(results)
    assert not gate.passed
    assert f"{missing} has no result" in gate.reasons


def test_no_results_at_all_blocks_with_four_reasons() -> None:
    gate = terraform_gate([])
    assert not gate.passed
    assert len(gate.reasons) == 4


def test_a_repeated_tool_counts_its_last_result() -> None:
    results = [*four("passed", "passed", "passed", "failed", high=2), result(CHECKOV, "passed")]
    assert terraform_gate(results).passed
    results = [*four("passed", "passed", "passed", "passed"), result(CHECKOV, "errored")]
    assert not terraform_gate(results).passed


def test_each_reason_names_what_to_fix() -> None:
    gate = terraform_gate(four("failed", "passed", "failed", "failed", high=3))
    text = " ".join(gate.reasons)
    assert "terraform_fmt failed" in text
    assert "tflint reported" in text
    assert "checkov reported 3 high-severity finding(s)" in text


def test_there_is_no_way_to_override_the_gate() -> None:
    """The function takes the results and nothing else: no flag, no ignore list, no role."""
    parameters = list(inspect.signature(terraform_gate).parameters)
    assert parameters == ["results"]


def test_results_reject_unknown_tools_statuses_and_severities() -> None:
    base: dict[str, Any] = result(TFLINT, "passed").model_dump()
    for bad in (
        {"tool": "terrascan"},
        {"status": "skipped"},
        {"severity_counts": {"HIGH": -1, "MEDIUM": 0, "LOW": 0}},
        {"severity_counts": {"CRITICAL": 1}},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            ToolResult.model_validate({**base, **bad})
    assert SeverityCounts().HIGH == 0


def test_a_validation_result_message_round_trips() -> None:
    message = ValidationFinished(
        job_id="00000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
        results=four("passed", "passed", "passed", "passed"),
        report={"key": "p/validation-report.json", "sha256": "a" * 64},  # type: ignore[arg-type]
    )
    assert parse_result(message.model_dump_json()) == message
