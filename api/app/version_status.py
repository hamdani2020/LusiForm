"""Derived status for versions and projects.

This module is the single place status is computed; callers never work it out
themselves (Requirement 7.3). Status is never stored. It is derived from `VersionFacts`,
which the repository layer reads from validation runs, diagram artifacts and deployments
(`StatusFactsRepository`).

Version status, first match wins:

- `sandbox_applied`: the latest succeeded deployment of the version is an apply.
- `validated`: every tool in `REQUIRED_TOOLS` has a latest run with exit code 0, and the
  diagram parity check passed.
- `draft`: anything else, including a version nothing has run against yet.

Project status is the latest version's status, except `needs_regeneration`: the latest
version's parameters differ from the latest validated version's, and the latest version
is itself newer. Hence a project whose only versions are drafts reads `draft`.

Extending: later specs add a field to `VersionFacts` (with a default), fill it in
`StatusFactsRepository`, and add a rule to `version_status`. Callers do not change.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Status(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    SANDBOX_APPLIED = "sandbox_applied"
    NEEDS_REGENERATION = "needs_regeneration"


# The four validators from the PRD, as recorded in `validation_runs.tool`. The
# validation-and-packaging spec must write exactly these names.
REQUIRED_TOOLS: frozenset[str] = frozenset(
    {"terraform_fmt", "terraform_validate", "tflint", "checkov"}
)


@dataclass(frozen=True, slots=True)
class VersionFacts:
    """Stored facts about one project version."""

    number: int
    parameters: Mapping[str, Any] = field(default_factory=dict)
    # Tools whose latest validation run for this version exited 0.
    tools_passed: frozenset[str] = frozenset()
    parity_passed: bool = False
    # The latest succeeded deployment of this version is an apply (not a later destroy).
    sandbox_applied: bool = False


def version_status(facts: VersionFacts) -> Status:
    if facts.sandbox_applied:
        return Status.SANDBOX_APPLIED
    if facts.tools_passed >= REQUIRED_TOOLS and facts.parity_passed:
        return Status.VALIDATED
    return Status.DRAFT


def _is_validated(facts: VersionFacts) -> bool:
    # A sandbox-applied version was validated first, so it counts as validated here.
    return version_status(facts) in (Status.VALIDATED, Status.SANDBOX_APPLIED)


def project_status(versions: Sequence[VersionFacts]) -> Status:
    """Status of a project from the facts of all its versions, in any order."""
    if not versions:
        return Status.DRAFT
    latest = max(versions, key=lambda v: v.number)
    validated = [v for v in versions if _is_validated(v)]
    if validated:
        latest_validated = max(validated, key=lambda v: v.number)
        if latest.number > latest_validated.number and (
            dict(latest.parameters) != dict(latest_validated.parameters)
        ):
            return Status.NEEDS_REGENERATION
    return version_status(latest)
