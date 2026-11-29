"""Generation jobs: request generation for a version and read a job's status."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import Role
from app.errors import NotAuthorized
from app.generation import enqueue_generation
from app.idempotency import run_idempotent
from app.routers.projects import IdempotencyKeyHeader

router = APIRouter(prefix="/api", dependencies=[Depends(get_request_context)])


class JobOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    status: str  # queued, running, succeeded, failed
    # A message safe to show the consultant; set only when the job failed.
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


def job_out(job: object) -> JobOut:
    """`job` is a repository `GenerationJob` row."""
    return JobOut(
        id=job.id,  # type: ignore[attr-defined]
        version_id=job.project_version_id,  # type: ignore[attr-defined]
        status=job.status,  # type: ignore[attr-defined]
        error=job.error,  # type: ignore[attr-defined]
        created_at=job.created_at,  # type: ignore[attr-defined]
        started_at=job.started_at,  # type: ignore[attr-defined]
        finished_at=job.finished_at,  # type: ignore[attr-defined]
    )


@router.post("/projects/{project_id}/versions/{version_id}/generate", status_code=202)
def request_generation(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    """The version's queued, running or succeeded job, or a new one if the last one failed."""

    def work(repos: TenantRepositories) -> JobOut:
        # Project and version first: another partner's resource answers 404 for every role.
        project = repos.projects.get(project_id)
        version = repos.project_versions.get_for_project(project_id, version_id)
        if not ctx.has_role(Role.CONSULTANT):
            raise NotAuthorized
        job, created = repos.generation_jobs.get_or_create(version.id)
        if created:
            template = repos.templates.get(version.template_version_id)
            enqueue_generation(
                repos, ctx, project=project, version=version, template=template, job=job
            )
        return job_out(job)

    return run_idempotent(request, ctx, db, idempotency_key, None, status_code=202, execute=work)


@router.get("/jobs/{job_id}")
def get_job(
    job_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> JobOut:
    with db.tenant(ctx) as repos:
        return job_out(repos.generation_jobs.get(job_id))
