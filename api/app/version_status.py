"""Derived status for versions and projects.

This module is the single place status is computed; callers never work it out
themselves (Requirement 7.3). Task 7.1 replaces `project_status` with the real
derivation from stored facts (validation runs, diagram parity, deployments).

Until those facts exist, every project reads as `draft`, whether or not it has a
version yet.
"""

from enum import StrEnum


class Status(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    SANDBOX_APPLIED = "sandbox_applied"
    NEEDS_REGENERATION = "needs_regeneration"


def version_status(version_number: int) -> Status:
    """Placeholder: no validation or deployment facts exist yet, so always `draft`."""
    return Status.DRAFT


def project_status(latest_version_number: int | None) -> Status:
    """Placeholder: no validation or deployment facts exist yet, so always `draft`."""
    return Status.DRAFT
