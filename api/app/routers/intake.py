"""Intake draft: read and save (partial saves allowed). Partner scope comes from the context.

Free-text notes are data: this module never logs request bodies or intake values, and
error messages name fields without echoing the submitted value.
"""

import re
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.idempotency import run_idempotent
from app.intake import IntakeValidationError, validate_partial
from app.routers.projects import IdempotencyKeyHeader

router = APIRouter(
    prefix="/api/projects/{project_id}/intake", dependencies=[Depends(get_request_context)]
)

_SUGGESTION_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
MAX_DISMISSED = 50


class IntakeDraftSave(BaseModel):
    """Both parts optional. `intake` holds only the fields being saved."""

    model_config = ConfigDict(extra="forbid")

    intake: dict[str, Any] = Field(default_factory=dict)
    # When given, replaces the stored list (so a suggestion can be un-dismissed).
    dismissed_suggestions: list[str] | None = Field(default=None, max_length=MAX_DISMISSED)

    @field_validator("dismissed_suggestions")
    @classmethod
    def _ids_well_formed(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for item in value:
            if len(item) > 100 or not _SUGGESTION_ID.match(item):
                raise ValueError("dismissed_suggestions: each id looks like 'group.parameter'")
        return list(dict.fromkeys(value))  # drop duplicates, keep order


class IntakeDraftOut(BaseModel):
    intake: dict[str, Any]
    dismissed_suggestions: list[str]
    updated_at: datetime | None
    updated_by: uuid.UUID | None
    updated_by_name: str | None


def _out(repos: TenantRepositories, region: str, draft: Any) -> IntakeDraftOut:
    """`draft` is a repository `IntakeDraft` row, or None when nothing was saved yet."""
    # Region is read-only and always comes from the project.
    if draft is None:
        return IntakeDraftOut(
            intake={"region": region},
            dismissed_suggestions=[],
            updated_at=None,
            updated_by=None,
            updated_by_name=None,
        )
    name: str | None = None
    if draft.updated_by is not None:
        try:
            user = repos.users.get(draft.updated_by)
            name = user.display_name or user.email
        except NotFound:
            name = None
    return IntakeDraftOut(
        intake={**draft.intake_json, "region": region},
        dismissed_suggestions=list(draft.dismissed_suggestions),
        updated_at=draft.updated_at,
        updated_by=draft.updated_by,
        updated_by_name=name,
    )


@router.get("")
def get_intake_draft(
    project_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> IntakeDraftOut:
    with db.tenant(ctx) as repos:
        project = repos.projects.get(project_id)
        try:
            draft: Any = repos.intake_drafts.get_for_project(project_id)
        except NotFound:
            draft = None
        return _out(repos, project.region, draft)


@router.put("", response_model=IntakeDraftOut)
def save_intake_draft(
    request: Request,
    project_id: uuid.UUID,
    body: IntakeDraftSave,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> IntakeDraftOut:
        return _save(repos, ctx, project_id, body)

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=200, execute=work)


def _save(
    repos: TenantRepositories, ctx: RequestContext, project_id: uuid.UUID, body: IntakeDraftSave
) -> IntakeDraftOut:
    # Look the project up first: another partner's project answers 404 for every
    # role, and only then does the role check run.
    project = repos.projects.get(project_id)
    if not ctx.has_role(Role.CONSULTANT):
        raise NotAuthorized

    fields = dict(body.intake)
    errors: dict[str, str] = {}
    if "region" in fields:
        submitted = fields.pop("region")
        if submitted != project.region:
            errors["region"] = (
                f"region: read-only, set by the project ({project.region}); "
                "create a new project to use another region"
            )
    try:
        valid = validate_partial(fields)
    except IntakeValidationError as exc:
        errors.update(exc.errors)
        valid = {}
    if errors:
        raise HTTPException(
            status_code=422, detail=[{"field": f, "msg": m} for f, m in errors.items()]
        )

    draft = repos.intake_drafts.merge(
        project_id,
        {**valid, "region": project.region},
        dismissed_suggestions=body.dismissed_suggestions,
    )
    return _out(repos, project.region, draft)
