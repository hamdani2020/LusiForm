"""Validation in the pipeline: enqueue, record results, the Terraform gate (tasks 4.1, 4.2, 4.4)."""

import hashlib
import inspect
import json
import uuid
from typing import Any

import pytest
from lusiform_common.messages import (
    PackageJob,
    ValidateJob,
    ValidationFailed,
    ValidationFinished,
    ValidationStarted,
    artifact_prefix,
)
from lusiform_common.messages import StoredObject as Stored
from lusiform_common.validation import (
    TOOLS,
    Finding,
    ReportGate,
    SeverityCounts,
    ToolResult,
    ValidationReport,
    terraform_gate,
)
from sqlalchemy.orm import Session

from app import pipeline
from app.artifacts import ArtifactUnavailable
from app.data.models import DiagramArtifact
from app.errors import NotFound
from app.results import UNEXPECTED_VALIDATION, Applied, apply_result
from tests.isolation.test_generation_jobs import (
    SHA,
    count,
    job_of,
    one_version,
    rows,
    succeeded_for,
)
from tests.isolation.test_status_derivation import _status
from tests.isolation.world import World


class FakeStore:
    """An artifact store that serves what a test put in it, and refuses other partners' keys."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.unavailable = False

    def read(self, partner_id: uuid.UUID, key: str) -> bytes:
        if self.unavailable:
            raise ArtifactUnavailable("down")
        if not key.startswith(f"{partner_id}/") or key not in self.objects:
            raise NotFound
        return self.objects[key]


def result(tool: str, status: str = "passed", high: int = 0, low: int = 0) -> ToolResult:
    return ToolResult(
        tool=tool,  # type: ignore[arg-type]
        tool_version="1.0.0",
        exit_code=0 if status == "passed" else 1,
        status=status,  # type: ignore[arg-type]
        severity_counts=SeverityCounts(HIGH=high, LOW=low),
        summary="ok",
    )


def passing() -> list[ToolResult]:
    return [result(tool) for tool in TOOLS]


def generated(world: World) -> tuple[str, dict[str, Any], uuid.UUID]:
    """A version whose generation succeeded, so its validate job exists. Returns the validate
    job id."""
    pid, version = one_version(world)
    gen = job_of(world, version["id"]).id
    apply_result(world.db, succeeded_for(world, version, gen))
    return pid, version, validate_job(world, version["id"])


def validate_job(world: World, version_id: str) -> uuid.UUID:
    found = rows(
        world,
        "SELECT id FROM generation_jobs WHERE project_version_id = :v AND kind = 'validate'",
        v=version_id,
    )
    assert len(found) == 1
    job_id: uuid.UUID = found[0].id
    return job_id


def report_for(
    version: dict[str, Any],
    job_id: uuid.UUID,
    world: World,
    results: list[ToolResult],
    findings: list[Finding] | None = None,
    *,
    manifest: str = SHA,
    report_results: list[ToolResult] | None = None,
    key: str | None = None,
) -> tuple[ValidationFinished, FakeStore]:
    prefix = artifact_prefix(
        world.a.partner_id, uuid.UUID(version["project_id"]), version["number"]
    )
    gate = terraform_gate(results)
    body = (
        ValidationReport(
            schema="lusiform.validation-report/1",
            template="startup",
            template_version="1.0.0",
            manifest_sha256=manifest,
            gate=ReportGate(passed=gate.passed, reasons=list(gate.reasons)),
            results=report_results or results,
            findings=findings or [],
            findings_truncated=False,
        )
        .model_dump_json(by_alias=True)
        .encode()
    )
    where = key or pipeline.validation_report_key(prefix, job_id)
    store = FakeStore()
    store.objects[where] = body
    finished = ValidationFinished(
        job_id=job_id,
        results=results,
        report=Stored(key=where, sha256=hashlib.sha256(body).hexdigest()),
    )
    return finished, store


def pass_parity(world: World, version_id: str) -> None:
    with Session(world.engine) as s:
        s.add(
            DiagramArtifact(
                partner_id=world.a.partner_id,
                project_version_id=uuid.UUID(version_id),
                validation_status="passed",
                parity_status="passed",
            )
        )
        s.commit()


def gate_state(world: World, version_id: str) -> pipeline.GateState:
    with world.db.system_tenant(world.a.partner_id) as repos:
        return pipeline.terraform_gate_for(repos, uuid.UUID(version_id))


def audit_actions(world: World) -> list[str]:
    return [
        r.action
        for r in rows(
            world, "SELECT action FROM audit_events WHERE partner_id = :p", p=world.a.partner_id
        )
    ]


# --- 4.1: enqueue ---------------------------------------------------------------------------


def test_a_successful_generation_queues_one_validate_job_through_the_outbox(world: World) -> None:
    _, version, job_id = generated(world)
    waiting = rows(world, "SELECT queue, payload_json FROM outbox WHERE queue = 'validation'")
    assert len(waiting) == 1
    message = ValidateJob.model_validate(waiting[0].payload_json)
    assert message.job_id == job_id
    assert message.version_id == uuid.UUID(version["id"])
    assert message.partner_id == world.a.partner_id
    assert message.manifest_sha256 == SHA
    assert message.template == "startup"
    assert "validation.requested" in audit_actions(world)


def test_a_repeated_generation_result_queues_no_second_validate_job(world: World) -> None:
    _, version, _ = generated(world)
    gen = job_of(world, version["id"]).id
    assert apply_result(world.db, succeeded_for(world, version, gen)) is Applied.DUPLICATE
    assert count(world, "generation_jobs", "kind = 'validate'") == 1
    assert count(world, "outbox", "queue = 'validation'") == 1


def test_the_validate_job_does_not_replace_the_generation_job(world: World) -> None:
    pid, version, _ = generated(world)
    gen = job_of(world, version["id"])
    assert gen.status == "succeeded"
    got = world.client().get(
        f"/api/projects/{pid}/versions/{version['id']}/generation",
        headers=world.a.accounts[next(iter(world.a.accounts))].headers,
    )
    assert got.json()["id"] == str(gen.id)


# --- 4.2: results ---------------------------------------------------------------------------


def test_started_marks_the_job_running_once(world: World) -> None:
    _, _, job_id = generated(world)
    assert apply_result(world.db, ValidationStarted(job_id=job_id)) is Applied.APPLIED
    assert apply_result(world.db, ValidationStarted(job_id=job_id)) is Applied.DUPLICATE
    assert rows(world, "SELECT status FROM generation_jobs WHERE id = :j", j=job_id)[0].status == (
        "running"
    )
    assert audit_actions(world).count("validation.started") == 1


def test_finished_stores_one_run_per_tool_and_the_findings(world: World) -> None:
    _, version, job_id = generated(world)
    findings = [
        Finding(
            tool="checkov", rule_id="CKV_AWS_1", severity="LOW", message="m", file="main.tf", line=2
        ),
        Finding(tool="tflint", rule_id="aws_x", severity="MEDIUM", message="w"),
    ]
    results = passing()
    results[3] = result("checkov", low=1)
    results[2] = result("tflint")
    finished, store = report_for(version, job_id, world, results, findings)
    assert apply_result(world.db, finished, store=store) is Applied.APPLIED

    runs = rows(
        world,
        "SELECT tool, status, validation_job_id FROM validation_runs WHERE project_version_id = :v",
        v=version["id"],
    )
    assert sorted(r.tool for r in runs) == sorted(TOOLS)
    assert {r.validation_job_id for r in runs} == {job_id}
    assert count(world, "validation_findings", "project_version_id = :v", v=version["id"]) == 2
    assert count(world, "artifacts", "kind = 'validation_report'") == 1
    assert rows(world, "SELECT status FROM generation_jobs WHERE id = :j", j=job_id)[0].status == (
        "succeeded"
    )
    assert "validation.finished" in audit_actions(world)


def test_a_repeated_finished_result_writes_nothing_more(world: World) -> None:
    _, version, job_id = generated(world)
    finished, store = report_for(version, job_id, world, passing())
    apply_result(world.db, finished, store=store)
    assert apply_result(world.db, finished, store=store) is Applied.DUPLICATE
    assert count(world, "validation_runs", "project_version_id = :v", v=version["id"]) == 4
    assert audit_actions(world).count("validation.finished") == 1


def test_a_passing_validation_without_parity_queues_no_package(world: World) -> None:
    pid, version, job_id = generated(world)
    finished, store = report_for(version, job_id, world, passing())
    apply_result(world.db, finished, store=store)
    assert count(world, "generation_jobs", "kind = 'package'") == 0
    assert gate_state(world, version["id"]).gate.passed is True
    assert _status(world, pid, version["id"]) == "draft"  # parity is still pending


def test_a_passing_validation_with_parity_queues_the_package_job(world: World) -> None:
    pid, version, job_id = generated(world)
    pass_parity(world, version["id"])
    finished, store = report_for(version, job_id, world, passing())
    apply_result(world.db, finished, store=store)

    assert _status(world, pid, version["id"]) == "validated"
    assert count(world, "generation_jobs", "kind = 'package'") == 1
    queued = rows(world, "SELECT payload_json FROM outbox WHERE queue = 'jobs'")
    packages = [
        PackageJob.model_validate(r.payload_json)
        for r in queued
        if r.payload_json["type"] == "package"
    ]
    assert len(packages) == 1
    assert packages[0].report.key == finished.report.key
    assert packages[0].manifest_sha256 == SHA
    # Asking again (for example when the diagram spec reports parity) queues no second job.
    with world.db.system_tenant(world.a.partner_id) as repos:
        assert (
            pipeline.maybe_enqueue_package(
                repos, repos.project_versions.get(uuid.UUID(version["id"]))
            )
            is False
        )
    assert count(world, "generation_jobs", "kind = 'package'") == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"tool": "terraform_fmt", "status": "failed"},
        {"tool": "terraform_validate", "status": "failed"},
        {"tool": "tflint", "status": "failed", "high": 1},
        {"tool": "checkov", "status": "failed", "high": 3},
        {"tool": "checkov", "status": "errored"},
        {"tool": "terraform_fmt", "status": "errored"},
    ],
)
def test_a_failed_or_errored_tool_blocks_the_gate_and_no_package_is_queued(
    world: World, bad: dict[str, Any]
) -> None:
    pid, version, job_id = generated(world)
    pass_parity(world, version["id"])
    results = [result(**bad) if r.tool == bad["tool"] else r for r in passing()]
    finished, store = report_for(version, job_id, world, results)
    apply_result(world.db, finished, store=store)

    state = gate_state(world, version["id"])
    assert state.state == "finished" and state.gate.passed is False
    assert _status(world, pid, version["id"]) == "draft"
    assert count(world, "generation_jobs", "kind = 'package'") == 0


def test_the_gate_is_computed_from_the_results_not_from_the_report(world: World) -> None:
    pid, version, job_id = generated(world)
    pass_parity(world, version["id"])
    failing = [result("checkov", "failed", high=2) if r.tool == "checkov" else r for r in passing()]
    finished, store = report_for(version, job_id, world, failing)
    # Tamper with the report's own claim: it says the gate passed.
    body = json.loads(store.objects[finished.report.key])
    body["gate"] = {"passed": True, "reasons": []}
    raw = json.dumps(body).encode()
    store.objects[finished.report.key] = raw
    finished = finished.model_copy(
        update={"report": Stored(key=finished.report.key, sha256=hashlib.sha256(raw).hexdigest())}
    )
    apply_result(world.db, finished, store=store)
    assert gate_state(world, version["id"]).gate.passed is False
    assert count(world, "generation_jobs", "kind = 'package'") == 0


@pytest.mark.parametrize(
    "problem",
    ["wrong_key", "bad_hash", "other_manifest", "disagrees", "missing", "not_json"],
)
def test_a_report_that_does_not_check_out_fails_the_job_and_stores_nothing(
    world: World, problem: str
) -> None:
    _, version, job_id = generated(world)
    results = passing()
    if problem == "wrong_key":
        finished, store = report_for(
            version, job_id, world, results, key=f"{world.a.partner_id}/x/y.json"
        )
    elif problem == "other_manifest":
        finished, store = report_for(version, job_id, world, results, manifest="f" * 64)
    elif problem == "disagrees":
        other = [result("checkov", "failed", high=1) if r.tool == "checkov" else r for r in results]
        finished, store = report_for(version, job_id, world, results, report_results=other)
    else:
        finished, store = report_for(version, job_id, world, results)
        if problem == "bad_hash":
            finished = finished.model_copy(
                update={"report": Stored(key=finished.report.key, sha256="0" * 64)}
            )
        elif problem == "missing":
            store.objects.clear()
        else:
            store.objects[finished.report.key] = b"not json"
            finished = finished.model_copy(
                update={
                    "report": Stored(
                        key=finished.report.key, sha256=hashlib.sha256(b"not json").hexdigest()
                    )
                }
            )
    assert apply_result(world.db, finished, store=store) is Applied.APPLIED

    job = rows(world, "SELECT status, error FROM generation_jobs WHERE id = :j", j=job_id)[0]
    assert (job.status, job.error) == ("failed", UNEXPECTED_VALIDATION)
    assert count(world, "validation_runs", "project_version_id = :v", v=version["id"]) == 0
    assert count(world, "validation_findings", "project_version_id = :v", v=version["id"]) == 0
    assert gate_state(world, version["id"]).gate.passed is False


def test_an_unreachable_bucket_leaves_the_message_to_be_redelivered(world: World) -> None:
    _, version, job_id = generated(world)
    finished, store = report_for(version, job_id, world, passing())
    store.unavailable = True
    with pytest.raises(ArtifactUnavailable):
        apply_result(world.db, finished, store=store)
    assert (
        rows(world, "SELECT status FROM generation_jobs WHERE id = :j", j=job_id)[0].status
        == "queued"
    )
    store.unavailable = False
    assert apply_result(world.db, finished, store=store) is Applied.APPLIED


def test_a_failed_validation_blocks_the_gate(world: World) -> None:
    pid, version, job_id = generated(world)
    pass_parity(world, version["id"])
    failed = ValidationFailed(
        job_id=job_id, code="files_modified", message="A project file was changed."
    )
    assert apply_result(world.db, failed) is Applied.APPLIED
    state = gate_state(world, version["id"])
    assert state.state == "failed" and state.error == "A project file was changed."
    assert state.gate.passed is False
    assert _status(world, pid, version["id"]) == "draft"


def test_a_result_for_the_wrong_kind_of_job_is_refused(world: World) -> None:
    _, version, job_id = generated(world)
    gen = job_of(world, version["id"]).id
    assert apply_result(world.db, ValidationStarted(job_id=gen)) is Applied.UNKNOWN_JOB
    from lusiform_common.messages import GenerationStarted

    assert apply_result(world.db, GenerationStarted(job_id=job_id)) is Applied.UNKNOWN_JOB


# --- 4.4: the gate ---------------------------------------------------------------------------


def test_before_any_result_the_gate_is_closed(world: World) -> None:
    _, version = one_version(world)
    assert gate_state(world, version["id"]).state == "none"
    assert gate_state(world, version["id"]).gate.passed is False
    gen = job_of(world, version["id"]).id
    apply_result(world.db, succeeded_for(world, version, gen))
    assert gate_state(world, version["id"]).state == "queued"
    assert gate_state(world, version["id"]).gate.passed is False
    apply_result(world.db, ValidationStarted(job_id=validate_job(world, version["id"])))
    assert gate_state(world, version["id"]).state == "running"
    assert gate_state(world, version["id"]).gate.passed is False


def test_export_needs_the_gate_and_the_parity_check(world: World) -> None:
    _, version, job_id = generated(world)
    finished, store = report_for(version, job_id, world, passing())
    apply_result(world.db, finished, store=store)
    with world.db.system_tenant(world.a.partner_id) as repos:
        allowed, reasons = pipeline.export_allowed(repos, uuid.UUID(version["id"]))
    assert allowed is False and reasons == ["the diagram parity check has not passed"]
    pass_parity(world, version["id"])
    with world.db.system_tenant(world.a.partner_id) as repos:
        assert pipeline.export_allowed(repos, uuid.UUID(version["id"])) == (True, [])


def test_the_gate_function_has_no_way_to_skip_a_check() -> None:
    assert list(inspect.signature(terraform_gate).parameters) == ["results"]
    for function in (
        pipeline.terraform_gate_for,
        pipeline.export_allowed,
        pipeline.maybe_enqueue_package,
    ):
        names = set(inspect.signature(function).parameters)
        assert not names & {"override", "force", "skip", "bypass", "ignore"}


def test_no_route_can_override_the_gate() -> None:
    from app.main import create_app

    words = ("override", "bypass", "force", "skip", "ignore")
    app = create_app()
    for route in app.routes:
        path = getattr(route, "path", "")
        assert not any(w in path.lower() for w in words), path
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        params = [
            p.name for p in dependant.query_params + dependant.body_params + dependant.header_params
        ]
        assert not any(any(w in p.lower() for w in words) for p in params), (path, params)
