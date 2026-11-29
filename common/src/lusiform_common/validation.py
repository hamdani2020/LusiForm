"""Validation results and the Terraform gate, shared by the validator and the API.

The validator runs four tools and reports one `ToolResult` each. The API stores them and decides
the **Terraform gate** with `terraform_gate`, the same pure function the validator uses when it
writes the report, so the two can never disagree.

The gate fails closed. It passes only when every one of the four tools has a result, none errored
(timed out or crashed), format and validate exited cleanly, tflint found no errors, and Checkov
found no high-severity finding. There is no override: this function has no parameter that could
skip a check, and no caller passes one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

# The four validators, in the fixed order results are reported.
TERRAFORM_FMT: Final = "terraform_fmt"
TERRAFORM_VALIDATE: Final = "terraform_validate"
TFLINT: Final = "tflint"
CHECKOV: Final = "checkov"
TOOLS = (TERRAFORM_FMT, TERRAFORM_VALIDATE, TFLINT, CHECKOV)

Tool = Literal["terraform_fmt", "terraform_validate", "tflint", "checkov"]
Status = Literal["passed", "failed", "errored"]
Severity = Literal["HIGH", "MEDIUM", "LOW"]
REPORT_SCHEMA: Final = "lusiform.validation-report/1"

MAX_FINDINGS = 1000
MAX_MESSAGE = 2000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SeverityCounts(_Model):
    HIGH: Annotated[int, Field(ge=0)] = 0
    MEDIUM: Annotated[int, Field(ge=0)] = 0
    LOW: Annotated[int, Field(ge=0)] = 0


class ToolResult(_Model):
    tool: Tool
    tool_version: Annotated[str, Field(min_length=1, max_length=50)]
    exit_code: int
    status: Status
    severity_counts: SeverityCounts
    summary: Annotated[str, Field(max_length=500)]


class Finding(_Model):
    tool: Tool
    rule_id: Annotated[str, Field(min_length=1, max_length=100)]
    severity: Severity
    message: Annotated[str, Field(min_length=1, max_length=MAX_MESSAGE)]
    # Relative to the project root. None when the tool names no file.
    file: Annotated[str, Field(max_length=500)] | None = None
    line: Annotated[int, Field(ge=1)] | None = None


@dataclass(frozen=True, slots=True)
class Gate:
    passed: bool
    reasons: tuple[str, ...]


def terraform_gate(results: Sequence[ToolResult]) -> Gate:
    """Pass or fail a version from its four results, with the reasons it failed."""
    by_tool: dict[str, ToolResult] = {}
    for result in results:
        by_tool[result.tool] = result  # a repeated tool: the last one counts
    reasons: list[str] = []

    for tool in TOOLS:
        found = by_tool.get(tool)
        if found is None:
            reasons.append(f"{tool} has no result")
        elif found.status == "errored":
            reasons.append(f"{tool} errored: {found.summary}")

    for tool in (TERRAFORM_FMT, TERRAFORM_VALIDATE):
        found = by_tool.get(tool)
        if found is not None and found.status == "failed":
            reasons.append(f"{tool} failed: {found.summary}")
    tflint = by_tool.get(TFLINT)
    if tflint is not None and tflint.status == "failed":
        reasons.append(f"tflint reported {tflint.severity_counts.HIGH} error(s)")
    checkov = by_tool.get(CHECKOV)
    if checkov is not None and (checkov.status == "failed" or checkov.severity_counts.HIGH > 0):
        reasons.append(f"checkov reported {checkov.severity_counts.HIGH} high-severity finding(s)")
    # A "passed" result that still counts a blocking finding is inconsistent: fail closed.
    for tool in (TERRAFORM_FMT, TERRAFORM_VALIDATE, TFLINT):
        found = by_tool.get(tool)
        if found is not None and found.status == "passed" and found.severity_counts.HIGH > 0:
            reasons.append(f"{tool} passed but counts blocking findings")
    return Gate(passed=not reasons, reasons=tuple(dict.fromkeys(reasons)))


class ReportGate(_Model):
    passed: bool
    reasons: list[Annotated[str, Field(max_length=600)]] = Field(max_length=20)


class ValidationReport(_Model):
    """`validation-report.json`, as the validator writes it and the API reads it back.

    The API does not trust `gate`: it recomputes the gate from `results` with `terraform_gate`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_id: Literal["lusiform.validation-report/1"] = Field(alias="schema")
    template: Annotated[str, Field(max_length=50)]
    template_version: Annotated[str, Field(max_length=20)]
    manifest_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    gate: ReportGate
    results: Annotated[list[ToolResult], Field(min_length=1, max_length=8)]
    findings: Annotated[list[Finding], Field(max_length=MAX_FINDINGS)]
    findings_truncated: bool
