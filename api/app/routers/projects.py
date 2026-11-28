"""Projects: create, list, read. Partner scope comes from the request context only."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.audit import record
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.data.repositories import ProjectSummary
from app.deps import get_database, get_request_context, require_roles
from app.enums import Role
from app.idempotency import run_idempotent
from app.intake import check_region
from app.version_status import Status, VersionFacts, project_status

router = APIRouter(prefix="/api/projects", dependencies=[Depends(get_request_context)])

IdempotencyKeyHeader = Annotated[
    str | None,
    Header(alias="Idempotency-Key", max_length=255),
]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Annotated[str, Field(min_length=1, max_length=200)]
    customer_name: Annotated[str, Field(min_length=1, max_length=200)]
    region: str

    @field_validator("region")
    @classmethod
    def _region_supported(cls, value: str) -> str:
        return check_region(value)


class ProjectOut(BaseModel):
    id: uuid.UUID
    name: str
    customer_name: str
    region: str
    current_version: int | None
    current_version_label: str | None
    status: Status
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime


def _out(summary: ProjectSummary, facts: list[VersionFacts]) -> ProjectOut:
    p = summary.project
    n = summary.current_version
    return ProjectOut(
        id=p.id,
        name=p.name,
        customer_name=p.customer_name,
        region=p.region,
        current_version=n,
        current_version_label=None if n is None else f"v{n}",
        status=project_status(facts),
        created_by=p.created_by,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


@router.post("", status_code=201, response_model=ProjectOut)
def create_project(
    request: Request,
    body: ProjectCreate,
    ctx: Annotated[RequestContext, Depends(require_roles(Role.CONSULTANT))],
    db: Annotated[Database, Depends(get_database)],
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> ProjectOut:
        project = repos.projects.add(
            body.name, customer_name=body.customer_name, region=body.region
        )
        record(
            repos,
            "project.create",
            "project",
            target_id=project.id,
            after={"name": body.name, "customer_name": body.customer_name, "region": body.region},
        )
        return _out(repos.projects.get_summary(project.id), [])

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=201, execute=work)


@router.get("")
def list_projects(
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    status: Status | None = None,
    owner: Literal["all", "me"] = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ProjectOut]:
    with db.tenant(ctx) as repos:
        summaries = repos.projects.list_summaries(created_by=ctx.user_id if owner == "me" else None)
        facts = repos.status_facts.for_partner()
    rows = [_out(s, facts.get(s.project.id, [])) for s in summaries]
    if status is not None:
        # Status is derived (version_status), so it is filtered after derivation.
        rows = [r for r in rows if r.status == status]
    return rows[offset : offset + limit]


@router.get("/{project_id}")
def get_project(
    project_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> ProjectOut:
    with db.tenant(ctx) as repos:
        summary = repos.projects.get_summary(project_id)
        return _out(summary, repos.status_facts.for_project(project_id))
