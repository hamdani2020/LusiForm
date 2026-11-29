"""The steps after generation: enqueue validation, decide the Terraform gate, enqueue packaging.

`enqueue_validation` is registered as the `on_generation_succeeded` hook. It runs inside the
result consumer's transaction, so the `validate` job row and its outbox message commit together
with the generation result. The validator reads only the files the manifest lists and refuses
any whose hash differs, so the job carries the manifest hash recorded at generation.

`terraform_gate_for` reads a version's current validation runs and returns the shared gate
(`lusiform_common.validation.terraform_gate`). There is no override: the function takes no
parameter that could skip a check, and no route calls anything that could.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

from lusiform_common.messages import (
    JOBS_QUEUE,
    VALIDATION_QUEUE,
    DiagramJob,
    PackageJob,
    StoredObject,
    ValidateJob,
)
from lusiform_common.validation import Gate, SeverityCounts, ToolResult, terraform_gate

from app.audit import record
from app.data.database import TenantRepositories
from app.enums import JobKind
from app.hooks import register_generation_succeeded

KIND_MANIFEST = "manifest"
KIND_VALIDATION_REPORT = "validation_report"
KIND_PACKAGE_BASE = "package_base"


def validation_report_key(prefix: str, job_id: uuid.UUID) -> str:
    return f"{prefix}validation/{job_id}/validation-report.json"


def enqueue_validation(repos: TenantRepositories, version: Any) -> None:
    """Create the version's `validate` job and its outbox message (once per version)."""
    job, created = repos.generation_jobs.get_or_create(version.id, JobKind.VALIDATE)
    if not created:
        return
    project = repos.projects.get(version.project_id)
    template = repos.templates.get(version.template_version_id)
    manifests = repos.artifacts.list_for_version(version.id, KIND_MANIFEST)
    if not manifests:
        raise RuntimeError("a generated version has no manifest artifact")
    message = ValidateJob(
        job_id=job.id,
        partner_id=project.partner_id,
        project_id=project.id,
        version_id=version.id,
        version_number=version.number,
        template=template.template_id,
        template_version=template.version,
        manifest_sha256=manifests[-1].sha256,
    )
    repos.outbox.add_message(VALIDATION_QUEUE, json.loads(message.model_dump_json()))
    record(
        repos,
        "validation.requested",
        "generation_job",
        target_id=job.id,
        after={"version_id": str(version.id), "version_number": version.number},
    )


def enqueue_diagram(repos: TenantRepositories, version: Any) -> tuple[Any, bool]:
    """The version's diagram job and whether this call created it.

    A queued, running or succeeded diagram job is returned as it is; a new job is made only after
    a failed one, or after one whose validation or parity check failed. The job message holds
    identifiers and the two hashes the worker checks, and has no field for diagram XML or layout.
    Needs the stored graph, so call it after generation.
    """
    graph = repos.architecture_graphs.for_version(version.id)
    manifests = repos.artifacts.list_for_version(version.id, KIND_MANIFEST)
    if not manifests:
        raise RuntimeError("a generated version has no manifest artifact")
    job, created = repos.generation_jobs.get_or_create(version.id, JobKind.DIAGRAM)
    if not created and job.status == "succeeded":
        # A diagram whose checks failed is not a finished diagram: asking again renders it again
        # (the same graph, so the same result unless the renderer or template was fixed).
        result = repos.diagrams.latest(version.id)
        if (
            result is not None
            and result.diagram_job_id == job.id
            and not (result.validation_status == "passed" and result.parity_status == "passed")
        ):
            job, created = repos.generation_jobs.create(version.id, JobKind.DIAGRAM), True
    if not created:
        return job, False
    project = repos.projects.get(version.project_id)
    template = repos.templates.get(version.template_version_id)
    message = DiagramJob(
        job_id=job.id,
        partner_id=project.partner_id,
        project_id=project.id,
        version_id=version.id,
        version_number=version.number,
        template=template.template_id,
        template_version=template.version,
        manifest_sha256=manifests[-1].sha256,
        graph_sha256=graph.sha256,
    )
    repos.outbox.add_message(JOBS_QUEUE, json.loads(message.model_dump_json()))
    record(
        repos,
        "diagram.requested",
        "generation_job",
        target_id=job.id,
        after={"version_id": str(version.id), "version_number": version.number},
    )
    return job, True


def _on_generation_succeeded(repos: TenantRepositories, version: Any) -> None:
    enqueue_validation(repos, version)
    enqueue_diagram(repos, version)


register_generation_succeeded(_on_generation_succeeded)


@dataclass(frozen=True, slots=True)
class GateState:
    """What the database says about a version's validation right now."""

    job_id: uuid.UUID | None
    # `none` (never requested), `queued`, `running`, `failed` (could not run) or `finished`.
    state: str
    error: str | None
    results: list[ToolResult]
    gate: Gate


NOT_VALIDATED = Gate(passed=False, reasons=("validation has not finished",))


def _tool_result(run: Any) -> ToolResult:
    return ToolResult(
        tool=run.tool,
        tool_version=run.tool_version,
        exit_code=run.exit_code,
        status=run.status,
        severity_counts=SeverityCounts(**run.severity_counts_json),
        summary=run.summary or "",
    )


def terraform_gate_for(repos: TenantRepositories, version_id: uuid.UUID) -> GateState:
    """The version's validation state and Terraform gate. Passes only on a finished validation
    whose four tool results satisfy `terraform_gate`; anything else is closed."""
    job = repos.generation_jobs.latest_for_version(version_id, JobKind.VALIDATE)
    if job is None:
        return GateState(None, "none", None, [], NOT_VALIDATED)
    if job.status in ("queued", "running"):
        return GateState(job.id, job.status, None, [], NOT_VALIDATED)
    if job.status == "failed":
        reason = "validation could not run"
        return GateState(job.id, "failed", job.error, [], Gate(False, (reason,)))
    runs = repos.validation_runs.for_job(version_id, job.id)
    results = [_tool_result(r) for r in runs]
    return GateState(job.id, "finished", None, results, terraform_gate(results))


def parity_passed(repos: TenantRepositories, version_id: uuid.UUID) -> bool:
    """Whether the diagram's parity check passed. False until the diagram spec supplies it."""
    return repos.status_facts.parity_passed(version_id)


def export_allowed(repos: TenantRepositories, version_id: uuid.UUID) -> tuple[bool, list[str]]:
    """Export gate: the Terraform gate and the diagram parity check, both. With the reasons."""
    state = terraform_gate_for(repos, version_id)
    reasons = list(state.gate.reasons)
    if not parity_passed(repos, version_id):
        reasons.append("the diagram parity check has not passed")
    return (state.gate.passed and not reasons), reasons


def maybe_enqueue_package(repos: TenantRepositories, version: Any) -> bool:
    """Queue the base-package job once the export gate allows it. Returns True if one was queued.

    Safe to call again: a queued, running or succeeded package job is reused, so repeated calls
    (after validation, after the diagram parity check) queue at most one.
    """
    allowed, _ = export_allowed(repos, version.id)
    if not allowed:
        return False
    state = terraform_gate_for(repos, version.id)
    reports = repos.artifacts.list_for_version(version.id, KIND_VALIDATION_REPORT)
    manifests = repos.artifacts.list_for_version(version.id, KIND_MANIFEST)
    if state.job_id is None or not reports or not manifests:
        return False
    job, created = repos.generation_jobs.get_or_create(version.id, JobKind.PACKAGE)
    if not created:
        return False
    report = reports[-1]
    message = PackageJob(
        job_id=job.id,
        partner_id=version.partner_id,
        project_id=version.project_id,
        version_id=version.id,
        version_number=version.number,
        manifest_sha256=manifests[-1].sha256,
        report=StoredObject(key=report.s3_key, sha256=report.sha256),
    )
    repos.outbox.add_message(JOBS_QUEUE, json.loads(message.model_dump_json()))
    record(
        repos,
        "package.requested",
        "generation_job",
        target_id=job.id,
        after={"version_id": str(version.id), "version_number": version.number},
    )
    return True
