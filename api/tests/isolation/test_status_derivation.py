"""Status is derived from stored facts and shown by the API (intake-and-versions task 7)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.data.models import (
    Deployment,
    DeploymentPlan,
    DiagramArtifact,
    GenerationJob,
    SandboxAccount,
    ValidationRun,
)
from app.enums import Role
from app.version_status import REQUIRED_TOOLS
from tests.isolation.test_versions_api import _cut, _project, templates  # noqa: F401
from tests.isolation.test_versions_parameters import EDITED, _put
from tests.isolation.world import World

SHA = "c" * 64


def _job(world: World, vid: str) -> uuid.UUID:
    """A finished validation job for the version. Runs belong to a job; the latest job counts."""
    with Session(world.engine) as s:
        job = GenerationJob(
            partner_id=world.a.partner_id,
            project_version_id=uuid.UUID(vid),
            kind="validate",
            status="succeeded",
        )
        s.add(job)
        s.commit()
        return job.id


def _run(
    world: World,
    vid: str,
    tool: str,
    exit_code: int,
    age: int = 0,
    *,
    job: uuid.UUID | None = None,
    status: str | None = None,
    high: int = 0,
) -> None:
    job = job or _job(world, vid)
    with Session(world.engine) as s:
        s.add(
            ValidationRun(
                partner_id=world.a.partner_id,
                project_version_id=uuid.UUID(vid),
                validation_job_id=job,
                tool=tool,
                tool_version="1",
                exit_code=exit_code,
                status=status or ("passed" if exit_code == 0 else "failed"),
                severity_counts_json={"HIGH": high, "MEDIUM": 0, "LOW": 0},
                created_at=datetime.now(UTC) - timedelta(seconds=age),
            )
        )
        s.commit()


def _validate(world: World, vid: str) -> None:
    job = _job(world, vid)
    for tool in REQUIRED_TOOLS:
        _run(world, vid, tool, 0, job=job)
    with Session(world.engine) as s:
        s.add(
            DiagramArtifact(
                partner_id=world.a.partner_id,
                project_version_id=uuid.UUID(vid),
                validation_status="passed",
                parity_status="passed",
            )
        )
        s.commit()


def _deploy(world: World, vid: str, action: str, status: str = "succeeded") -> None:
    with Session(world.engine) as s:
        sandbox = s.execute(
            select(SandboxAccount).where(SandboxAccount.partner_id == world.a.partner_id)
        ).scalar_one_or_none()
        if sandbox is None:  # one sandbox account per partner
            sandbox = SandboxAccount(
                partner_id=world.a.partner_id,
                aws_account_id="123456789012",
                role_arn="arn:aws:iam::123456789012:role/lusiform-sandbox",
                external_id_ref="ref",
            )
            s.add(sandbox)
            s.flush()
        plan = DeploymentPlan(
            partner_id=world.a.partner_id,
            project_version_id=uuid.UUID(vid),
            sandbox_account_id=sandbox.id,
            action=action,
            plan_hash=SHA,
            plan_output_s3_key="p.txt",
            state_serial=1,
        )
        s.add(plan)
        s.flush()
        s.add(
            Deployment(partner_id=world.a.partner_id, plan_id=plan.id, action=action, status=status)
        )
        s.commit()


def _status(world: World, pid: str, vid: str) -> str:
    h = world.a[Role.CONSULTANT].headers
    got = world.client().get(f"/api/projects/{pid}/versions/{vid}", headers=h).json()
    return str(got["status"])


def _project_status(world: World, pid: str) -> str:
    h = world.a[Role.CONSULTANT].headers
    return str(world.client().get(f"/api/projects/{pid}", headers=h).json()["status"])


def _listed(world: World, pid: str) -> dict[str, Any]:
    h = world.a[Role.CONSULTANT].headers
    rows = world.client().get(f"/api/projects/{pid}/versions", headers=h).json()
    return {r["id"]: r["status"] for r in rows}


def test_new_project_and_version_are_draft(world: World) -> None:
    pid = _project(world)
    assert _project_status(world, pid) == "draft"
    vid = _cut(world, pid).json()["id"]
    assert _cut(world, pid).json()["status"] == "draft"
    assert _status(world, pid, vid) == "draft"
    assert _project_status(world, pid) == "draft"


def test_validation_makes_a_version_validated(world: World) -> None:
    pid = _project(world)
    vid = _cut(world, pid).json()["id"]
    partial = _job(world, vid)
    for tool in sorted(REQUIRED_TOOLS)[:3]:
        _run(world, vid, tool, 0, job=partial)
    assert _status(world, pid, vid) == "draft"  # one tool and parity still missing
    _validate(world, vid)
    assert _status(world, pid, vid) == "validated"
    assert _project_status(world, pid) == "validated"
    assert _listed(world, pid)[vid] == "validated"


def test_latest_validation_job_decides(world: World) -> None:
    pid = _project(world)
    vid = _cut(world, pid).json()["id"]
    _validate(world, vid)
    _run(world, vid, "checkov", 1)  # a newer job whose only result is a failing checkov
    assert _status(world, pid, vid) == "draft"


def test_a_run_counts_by_status_not_by_exit_code(world: World) -> None:
    pid = _project(world)
    vid = _cut(world, pid).json()["id"]
    job = _job(world, vid)
    for tool in REQUIRED_TOOLS:
        # Checkov exits 1 when it finds only low-severity issues; the run still passed.
        _run(world, vid, tool, 1, job=job, status="passed")
    with Session(world.engine) as s:
        s.add(
            DiagramArtifact(
                partner_id=world.a.partner_id,
                project_version_id=uuid.UUID(vid),
                validation_status="passed",
                parity_status="passed",
            )
        )
        s.commit()
    assert _status(world, pid, vid) == "validated"


def test_an_errored_run_or_a_passed_run_with_high_findings_never_validates(world: World) -> None:
    pid = _project(world)
    errored = _cut(world, pid).json()["id"]
    job = _job(world, errored)
    for tool in REQUIRED_TOOLS:
        _run(world, errored, tool, 0, job=job, status="errored" if tool == "tflint" else "passed")
    inconsistent = _cut(world, pid).json()["id"]
    job = _job(world, inconsistent)
    for tool in REQUIRED_TOOLS:
        _run(
            world,
            inconsistent,
            tool,
            0,
            job=job,
            status="passed",
            high=1 if tool == "checkov" else 0,
        )
    with Session(world.engine) as s:
        for vid in (errored, inconsistent):
            s.add(
                DiagramArtifact(
                    partner_id=world.a.partner_id,
                    project_version_id=uuid.UUID(vid),
                    validation_status="passed",
                    parity_status="passed",
                )
            )
        s.commit()
    assert _status(world, pid, errored) == "draft"
    assert _status(world, pid, inconsistent) == "draft"


def test_parameter_edit_after_validation_needs_regeneration(world: World) -> None:
    pid = _project(world)
    v1 = _cut(world, pid).json()
    _validate(world, v1["id"])
    v2 = _put(world, pid, v1["id"], EDITED).json()["version"]
    assert v2["status"] == "draft"
    assert _project_status(world, pid) == "needs_regeneration"
    assert _status(world, pid, v1["id"]) == "validated"  # an old version keeps its own status

    h = world.a[Role.CONSULTANT].headers
    projects = world.client().get("/api/projects?status=needs_regeneration", headers=h).json()
    assert [p["id"] for p in projects] == [pid]

    _validate(world, v2["id"])
    assert _project_status(world, pid) == "validated"


def test_apply_and_destroy(world: World) -> None:
    pid = _project(world)
    vid = _cut(world, pid).json()["id"]
    _validate(world, vid)
    _deploy(world, vid, "apply", status="failed")
    assert _status(world, pid, vid) == "validated"  # a failed apply changes nothing
    _deploy(world, vid, "apply")
    assert _status(world, pid, vid) == "sandbox_applied"
    assert _project_status(world, pid) == "sandbox_applied"
    _deploy(world, vid, "destroy")
    assert _status(world, pid, vid) == "validated"
