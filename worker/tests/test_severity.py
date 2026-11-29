"""The Checkov severity map (validation-and-packaging tasks 2.2 and 2.3)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import severity
from app.severity import HIGH, LOW, MEDIUM, SeverityMapError
from tests.templates_support import TEMPLATES_ROOT, VERSION_DIR, load_inventory
from tools import generate_severity_map as generator

needs_checkov = pytest.mark.skipif(
    shutil.which("checkov") is None, reason="checkov is not installed"
)


def installed_version() -> str:
    return generator.checkov_version()


# --- the map itself ---


def test_the_map_loads_and_names_its_checkov_version() -> None:
    loaded = severity.load()
    assert loaded.checkov
    assert loaded.checks
    assert set(loaded.checks.values()) <= {HIGH, MEDIUM, LOW}


@needs_checkov
def test_the_map_is_for_the_pinned_checkov_and_the_template_pin() -> None:
    template = json.loads((VERSION_DIR / "template.json").read_text())
    assert severity.load().checkov == template["tools"]["checkov"] == installed_version()
    assert severity.for_checkov(installed_version()).checkov == installed_version()


def test_another_checkov_version_is_refused() -> None:
    with pytest.raises(SeverityMapError, match="Checkov 9.9.9"):
        severity.for_checkov("9.9.9")


def test_an_unmapped_check_is_high() -> None:
    loaded = severity.load()
    assert not loaded.is_mapped("CKV_AWS_999999")
    assert loaded.severity("CKV_AWS_999999") == HIGH
    assert loaded.severity("CKV_MADE_UP_1") == HIGH


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "{}",
        '{"checkov": "1", "checks": []}',
        '{"checkov": "1", "checks": {"A": "CRITICAL"}}',
        '{"checkov": "", "checks": {"A": "HIGH"}}',
        '{"checkov": "1", "checks": {"A": "high"}}',
    ],
)
def test_a_malformed_map_is_refused(raw: str) -> None:
    with pytest.raises(SeverityMapError):
        severity.parse(raw)


def test_a_missing_file_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(SeverityMapError, match="cannot be read"):
        severity.load(tmp_path / "nope.json")


# --- the design's rules, on real check ids ---


@pytest.mark.parametrize(
    ("check_id", "expected"),
    [
        ("CKV_AWS_16", HIGH),  # RDS encrypted at rest
        ("CKV_AWS_17", HIGH),  # RDS not publicly accessible
        ("CKV_AWS_24", HIGH),  # no ingress from 0.0.0.0/0 to port 22
        ("CKV_AWS_111", HIGH),  # IAM write access without constraints
        ("CKV_AWS_355", HIGH),  # IAM "*" resource
        ("CKV_AWS_18", LOW),  # S3 access logging
        ("CKV_AWS_338", LOW),  # log retention
        ("CKV_AWS_226", MEDIUM),  # minor upgrades
    ],
)
def test_encryption_exposure_and_iam_are_high_and_logging_is_low(
    check_id: str, expected: str
) -> None:
    assert severity.load().severity(check_id) == expected


def test_the_template_reviews_decisions_are_in_the_map_with_their_reasons() -> None:
    data = json.loads((severity.MAP_PATH).read_text())
    accepted = json.loads((VERSION_DIR / "fixtures" / "checkov-accepted.json").read_text())[
        "accepted"
    ]
    assert set(accepted) <= set(data["overrides"])
    for check_id, entry in accepted.items():
        assert data["checks"][check_id] == entry["severity"]
        assert data["overrides"][check_id]["reason"] == entry["reason"]
        assert data["rule_basis"][check_id] == "override"


# --- coverage: every check of the pinned Checkov is mapped (task 2.3) ---


@needs_checkov
def test_every_terraform_check_of_the_pinned_checkov_is_mapped() -> None:
    listed = set(generator.list_checks())
    mapped = set(severity.load().checks)
    assert listed, "checkov listed no checks"
    assert listed - mapped == set(), "checks with no severity (they would all be treated as HIGH)"
    assert mapped - listed == set(), "map entries for checks this Checkov no longer has"


@needs_checkov
def test_the_committed_map_is_what_the_generator_writes() -> None:
    assert generator.render(generator.build()) == severity.MAP_PATH.read_text(), (
        "run: python -m tools.generate_severity_map, then review the diff"
    )


def test_the_template_only_creates_aws_resources_so_other_providers_checks_cannot_fire() -> None:
    types = {e["type"] for e in load_inventory()["resources"]}
    assert all(t.startswith("aws_") for t in types)


# --- Checkov's own behaviour that the map depends on ---


@needs_checkov
def test_open_source_checkov_reports_no_severity_so_the_map_is_needed() -> None:
    project = TEMPLATES_ROOT / "startup" / "1.0.0" / "fixtures" / "insecure"
    command = [
        "checkov",
        "-d",
        str(project),
        "--framework",
        "terraform",
        "--skip-download",
        "--compact",
        "-o",
        "json",
    ]
    result = subprocess.run(  # noqa: S603
        command,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    report = json.loads(result.stdout)
    report = report[0] if isinstance(report, list) else report
    failed = report["results"]["failed_checks"]
    assert failed, "the insecure fixture should fail checks"
    assert {c.get("severity") for c in failed} == {None}, (
        "Checkov now reports severities: review how the map and the gate use them"
    )
