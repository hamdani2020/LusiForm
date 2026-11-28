"""Status derivation from fixture facts (intake-and-versions task 7.2)."""

from typing import Any

import pytest

from app.version_status import (
    REQUIRED_TOOLS,
    Status,
    VersionFacts,
    project_status,
    version_status,
)

P1: dict[str, Any] = {"compute": {"min_tasks": 2}}
P2: dict[str, Any] = {"compute": {"min_tasks": 3}}


def facts(
    number: int,
    params: dict[str, Any] = P1,
    *,
    tools: frozenset[str] = frozenset(),
    parity: bool = False,
    applied: bool = False,
) -> VersionFacts:
    return VersionFacts(
        number=number,
        parameters=params,
        tools_passed=tools,
        parity_passed=parity,
        sandbox_applied=applied,
    )


def validated(number: int, params: dict[str, Any] = P1) -> VersionFacts:
    return facts(number, params, tools=REQUIRED_TOOLS, parity=True)


def test_version_with_no_facts_is_draft() -> None:
    assert version_status(facts(1)) is Status.DRAFT


def test_version_is_validated_only_when_all_four_tools_and_parity_passed() -> None:
    assert version_status(validated(1)) is Status.VALIDATED
    assert len(REQUIRED_TOOLS) == 4
    for missing in REQUIRED_TOOLS:
        partial = facts(1, tools=REQUIRED_TOOLS - {missing}, parity=True)
        assert version_status(partial) is Status.DRAFT, missing
    assert version_status(facts(1, tools=REQUIRED_TOOLS, parity=False)) is Status.DRAFT


def test_sandbox_applied_wins() -> None:
    assert version_status(facts(1, applied=True)) is Status.SANDBOX_APPLIED
    assert (
        version_status(facts(1, tools=REQUIRED_TOOLS, parity=True, applied=True))
        is Status.SANDBOX_APPLIED
    )


def test_unknown_tools_do_not_count() -> None:
    assert version_status(facts(1, tools=frozenset({"other"}), parity=True)) is Status.DRAFT


def test_project_without_versions_is_draft() -> None:
    assert project_status([]) is Status.DRAFT


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ([facts(1)], Status.DRAFT),
        ([validated(1)], Status.VALIDATED),
        ([facts(1, applied=True)], Status.SANDBOX_APPLIED),
        # Newer version, different parameters, not validated: needs regeneration.
        ([validated(1), facts(2, P2)], Status.NEEDS_REGENERATION),
        # Order of the input does not matter.
        ([facts(2, P2), validated(1)], Status.NEEDS_REGENERATION),
        # Newer version with the same parameters as the validated one: its own status.
        ([validated(1), facts(2, P1)], Status.DRAFT),
        # The newer version is itself validated: no regeneration needed.
        ([validated(1), validated(2, P2)], Status.VALIDATED),
        # Only drafts: there is nothing to regenerate from.
        ([facts(1), facts(2, P2)], Status.DRAFT),
        # Applied latest version beats an older validated one.
        ([validated(1), facts(2, P2, applied=True)], Status.SANDBOX_APPLIED),
        # Latest validated is the one compared, not the first.
        ([validated(1), validated(2, P2), facts(3, P2)], Status.DRAFT),
        ([validated(1), validated(2, P2), facts(3, P1)], Status.NEEDS_REGENERATION),
    ],
)
def test_project_status(versions: list[VersionFacts], expected: Status) -> None:
    assert project_status(versions) is expected
