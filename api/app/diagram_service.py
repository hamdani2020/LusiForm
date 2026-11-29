"""Diagram functions shared by the routes and the agent's tools.

Plain functions with schema-checked inputs. They take the request context and the database, so
every call is scoped to the caller's partner and project exactly like an endpoint, and every call
is logged with the project id, user id and parameters (never intake text).

None of them accepts or returns draw.io XML written by anyone: the diagram is always rendered by
the worker from the stored graph. `DiagramRef` forbids extra fields, so a call that tries to pass
`xml`, `layout` or `positions` is refused before anything runs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from lusiform_common import get_logger
from pydantic import BaseModel, ConfigDict

from app import pipeline
from app.artifacts import ArtifactReader, ArtifactUnavailable, read_json
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.enums import JobKind, Role
from app.errors import NotAuthorized, NotFound

log = get_logger("api.diagram")


class DiagramNotReady(Exception):  # noqa: N818 - domain name
    """The version has no stored graph yet (generation has not finished)."""


class DiagramRef(BaseModel):
    """The only input to any diagram function: which version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: uuid.UUID
    version_id: uuid.UUID


class MismatchOut(BaseModel):
    type: str
    subject: str
    where: str


class DiagramJobOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    status: str  # queued, running, succeeded, failed
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class DiagramResult(BaseModel):
    # none (no diagram job yet), queued, running, failed (could not render) or ready.
    state: Literal["none", "queued", "running", "failed", "ready"]
    job_id: uuid.UUID | None
    error: str | None
    # pending until a result exists, then passed or failed.
    validation: str
    validation_problems: list[str]
    parity: str
    mismatches: list[MismatchOut]
    # Both checks passed: the files may be downloaded and the export gate may open.
    downloads_allowed: bool
    # The preview SVG exists (even when a check failed, so the mismatch can be seen).
    preview_available: bool
    finished_at: datetime | None


def _log(ctx: RequestContext, name: str, ref: DiagramRef) -> None:
    log.info(
        "diagram function",
        function=name,
        project_id=str(ref.project_id),
        user_id=str(ctx.user_id),
        parameters=ref.model_dump(mode="json"),
    )


def _version(repos: TenantRepositories, ref: DiagramRef) -> Any:
    repos.projects.get(ref.project_id)  # another partner's project is a 404 for every role
    return repos.project_versions.get_for_project(ref.project_id, ref.version_id)


def _job_out(job: Any) -> DiagramJobOut:
    return DiagramJobOut(
        id=job.id,
        version_id=job.project_version_id,
        status=job.status,
        error=job.error,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


def result_for(repos: TenantRepositories, version_id: uuid.UUID) -> DiagramResult:
    """The version's diagram state and check results, read from the database."""
    job = repos.generation_jobs.latest_for_version(version_id, JobKind.DIAGRAM)
    row = repos.diagrams.latest(version_id)
    if job is None:
        return DiagramResult(
            state="none",
            job_id=None,
            error=None,
            validation="pending",
            validation_problems=[],
            parity="pending",
            mismatches=[],
            downloads_allowed=False,
            preview_available=False,
            finished_at=None,
        )
    state: Literal["queued", "running", "failed", "ready"]
    state = "ready" if job.status == "succeeded" else job.status  # type: ignore[assignment]
    # A newer job that has not finished hides an older result: the old one is not current.
    current = row if row is not None and row.diagram_job_id == job.id else None
    validation = "pending" if current is None else current.validation_status
    parity = "pending" if current is None else current.parity_status
    return DiagramResult(
        state=state,
        job_id=job.id,
        error=job.error,
        validation=validation,
        validation_problems=[] if current is None else list(current.validation_problems_json),
        parity=parity,
        mismatches=[] if current is None else [MismatchOut(**m) for m in current.mismatches_json],
        downloads_allowed=current is not None and validation == "passed" and parity == "passed",
        preview_available=current is not None,
        finished_at=job.finished_at,
    )


def build_architecture_model(
    db: Database, ctx: RequestContext, store: ArtifactReader, ref: DiagramRef
) -> dict[str, Any]:
    """The version's stored architecture graph. Read only; the model cannot write one."""
    _log(ctx, "build_architecture_model", ref)
    with db.tenant(ctx) as repos:
        version = _version(repos, ref)
        row = repos.architecture_graphs.for_version(version.id)
        key = row.graph_json_s3_key
    try:
        return read_json(store, ctx.partner_id, key)
    except ArtifactUnavailable:
        raise NotFound from None


def request_diagram_in(
    repos: TenantRepositories, ctx: RequestContext, ref: DiagramRef
) -> DiagramJobOut:
    """`render_drawio` inside a transaction the caller already holds (the route's idempotent
    request). Consultants only; 409-worthy `DiagramNotReady` until the graph is stored."""
    version = _version(repos, ref)
    if not ctx.has_role(Role.CONSULTANT):
        raise NotAuthorized
    try:
        repos.architecture_graphs.for_version(version.id)
    except NotFound:
        raise DiagramNotReady from None
    job, _created = pipeline.enqueue_diagram(repos, version)
    return _job_out(job)


def render_drawio(db: Database, ctx: RequestContext, ref: DiagramRef) -> DiagramJobOut:
    """Request the version's diagram job: the live one if there is one, else a new one."""
    _log(ctx, "render_drawio", ref)
    with db.tenant(ctx) as repos:
        return request_diagram_in(repos, ctx, ref)


def get_diagram_validation(db: Database, ctx: RequestContext, ref: DiagramRef) -> DiagramResult:
    """Validation and parity results of the version's diagram."""
    _log(ctx, "get_diagram_validation", ref)
    with db.tenant(ctx) as repos:
        version = _version(repos, ref)
        return result_for(repos, version.id)
