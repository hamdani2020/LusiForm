"""Project versions: cut a version from the intake draft.

A version is immutable once created. Free-text notes are data: nothing here logs intake
values, and validation messages name fields without echoing submitted values.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from app.audit import record
from app.config import ApiSettings, get_settings
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.generation import enqueue_generation
from app.idempotency import run_idempotent
from app.intake import Intake
from app.parameter_schema import validate_parameters
from app.routers.projects import IdempotencyKeyHeader
from app.suggestions import schema_defaults, suggest_parameters
from app.version_status import Status, version_status

router = APIRouter(
    prefix="/api/projects/{project_id}/versions", dependencies=[Depends(get_request_context)]
)

TEMPLATE_ID = "startup"


class VersionSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    number: int
    label: str  # v1, v2, ...
    template_version_id: uuid.UUID
    template_version: str  # semver, e.g. 1.0.0
    status: Status
    source_version_id: uuid.UUID | None
    created_by: uuid.UUID
    created_by_name: str | None  # display name, else email; None if the user is gone
    created_at: datetime


class VersionOut(VersionSummary):
    intake: dict[str, Any]
    parameters: dict[str, Any]


def version_statuses(repos: TenantRepositories, project_id: uuid.UUID) -> dict[int, Status]:
    """Derived status of every version of the project, by version number."""
    return {f.number: version_status(f) for f in repos.status_facts.for_project(project_id)}


def creator_names(repos: TenantRepositories, versions: Any) -> dict[uuid.UUID, str | None]:
    """Display name (else email) of each distinct creator, looked up once per user."""
    names: dict[uuid.UUID, str | None] = {}
    for user_id in {v.created_by for v in versions}:
        try:
            user = repos.users.get(user_id)
            names[user_id] = user.display_name or user.email
        except NotFound:
            names[user_id] = None
    return names


def _summary_fields(
    version: Any, template: Any, status: Status, creator: str | None
) -> dict[str, Any]:
    return {
        "id": version.id,
        "project_id": version.project_id,
        "number": version.number,
        "label": f"v{version.number}",
        "template_version_id": version.template_version_id,
        "template_version": template.version,
        "status": status,
        "source_version_id": version.source_version_id,
        "created_by": version.created_by,
        "created_by_name": creator,
        "created_at": version.created_at,
    }


def version_summary(
    version: Any, template: Any, status: Status, creator: str | None
) -> VersionSummary:
    """`version` and `template` are repository rows (`ProjectVersion`, `TemplateVersion`)."""
    return VersionSummary(**_summary_fields(version, template, status, creator))


def version_out(version: Any, template: Any, status: Status, creator: str | None) -> VersionOut:
    """Full version: intake and parameters exactly as stored."""
    return VersionOut(
        **_summary_fields(version, template, status, creator),
        intake=version.intake_json,
        parameters=version.parameters_json,
    )


def _intake_errors(exc: ValidationError) -> list[dict[str, str]]:
    """One message per problem, naming the field and never echoing the submitted value."""
    out: list[dict[str, str]] = []
    for err in exc.errors(include_input=False, include_context=False, include_url=False):
        field = str(err["loc"][0]) if err["loc"] else "intake"
        out.append({"field": field, "msg": f"{field}: {err['msg']}"})
    return out


def _apply_dismissals(
    params: dict[str, Any], schema: dict[str, Any], dismissed: list[str]
) -> dict[str, Any]:
    """A dismissed suggestion ("group.parameter") keeps the template default instead."""
    defaults = schema_defaults(schema)
    for suggestion_id in dismissed:
        group, _, name = suggestion_id.partition(".")
        if name in defaults.get(group, {}):
            params.setdefault(group, {})[name] = defaults[group][name]
    return params


def cut_version(
    repos: TenantRepositories, ctx: RequestContext, settings: ApiSettings, project_id: uuid.UUID
) -> VersionOut:
    # Project first: another partner's project answers 404 for every role.
    project = repos.projects.get(project_id)
    if not ctx.has_role(Role.CONSULTANT):
        raise NotAuthorized

    try:
        draft = repos.intake_drafts.get_for_project(project_id)
    except NotFound:
        raise HTTPException(
            status_code=422, detail=[{"field": "intake", "msg": "intake: no draft saved yet"}]
        ) from None
    try:
        # Region is read-only and always the project's.
        intake = Intake.model_validate({**draft.intake_json, "region": project.region})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_intake_errors(exc)) from None

    template = repos.templates.newest(TEMPLATE_ID, settings.allowed_template_statuses)
    if template is None:
        raise HTTPException(
            status_code=409, detail="No template version is available for use in this environment"
        )

    parameters = _apply_dismissals(
        suggest_parameters(intake, template.schema_json),
        template.schema_json,
        list(draft.dismissed_suggestions),
    )
    version = repos.project_versions.create(
        project_id,
        template_version_id=template.id,
        intake_json=intake.model_dump(mode="json", exclude_none=True),
        parameters_json=parameters,
    )
    # No intake values in the audit row: ids and the number only.
    record(
        repos,
        "version.create",
        "project_version",
        target_id=version.id,
        after={
            "project_id": str(project_id),
            "number": version.number,
            "template_version_id": str(template.id),
            "template_version": template.version,
        },
    )
    # Same transaction: the job and its outbox message exist if and only if the version does.
    enqueue_generation(repos, ctx, project=project, version=version, template=template)
    return version_out(
        version,
        template,
        version_statuses(repos, project_id)[version.number],
        creator_names(repos, [version])[version.created_by],
    )


@router.post("", status_code=201, response_model=VersionOut)
def create_version(
    request: Request,
    project_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> VersionOut:
        return cut_version(repos, ctx, settings, project_id)

    return run_idempotent(request, ctx, db, idempotency_key, None, status_code=201, execute=work)


@router.get("")
def list_versions(
    project_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> list[VersionSummary]:
    with db.tenant(ctx) as repos:
        repos.projects.get(project_id)  # 404 for a missing or another partner's project
        versions = repos.project_versions.list_for_project(project_id)
        templates = {
            tid: repos.templates.get(tid) for tid in {v.template_version_id for v in versions}
        }
        statuses = version_statuses(repos, project_id)
        names = creator_names(repos, versions)
        return [
            version_summary(
                v, templates[v.template_version_id], statuses[v.number], names[v.created_by]
            )
            for v in versions
        ]


class FieldChange(BaseModel):
    field: str  # dotted path, e.g. network.az_count
    old: Any = None  # None when the field is absent from version a
    new: Any = None  # None when the field is absent from version b


class VersionCompare(BaseModel):
    a: VersionSummary
    b: VersionSummary
    intake: list[FieldChange]
    parameters: list[FieldChange]


_ABSENT = object()


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """Nested dicts become dotted paths; any other value (including lists) is a leaf."""
    if isinstance(value, dict) and value:
        out: dict[str, Any] = {}
        for key, inner in value.items():
            out.update(_flatten(inner, f"{prefix}.{key}" if prefix else str(key)))
        return out
    return {prefix: value}


def diff_fields(old: dict[str, Any], new: dict[str, Any]) -> list[FieldChange]:
    """Fields whose values differ, sorted by path, with old and new values."""
    flat_old, flat_new = _flatten(old), _flatten(new)
    changes: list[FieldChange] = []
    for path in sorted(flat_old.keys() | flat_new.keys()):
        before = flat_old.get(path, _ABSENT)
        after = flat_new.get(path, _ABSENT)
        if before != after:
            changes.append(
                FieldChange(
                    field=path,
                    old=None if before is _ABSENT else before,
                    new=None if after is _ABSENT else after,
                )
            )
    return changes


# Registered before "/{version_id}" so "compare" is not parsed as a version id.
@router.get("/compare")
def compare_versions(
    project_id: uuid.UUID,
    a: uuid.UUID,
    b: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> VersionCompare:
    with db.tenant(ctx) as repos:
        repos.projects.get(project_id)
        # Scoped to the project: another project's or partner's id answers like a missing one.
        va = repos.project_versions.get_for_project(project_id, a)
        vb = repos.project_versions.get_for_project(project_id, b)
        statuses = version_statuses(repos, project_id)
        names = creator_names(repos, [va, vb])
        return VersionCompare(
            a=version_summary(
                va,
                repos.templates.get(va.template_version_id),
                statuses[va.number],
                names[va.created_by],
            ),
            b=version_summary(
                vb,
                repos.templates.get(vb.template_version_id),
                statuses[vb.number],
                names[vb.created_by],
            ),
            intake=diff_fields(va.intake_json, vb.intake_json),
            parameters=diff_fields(va.parameters_json, vb.parameters_json),
        )


@router.get("/{version_id}")
def get_version(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
) -> VersionOut:
    with db.tenant(ctx) as repos:
        repos.projects.get(project_id)
        version = repos.project_versions.get_for_project(project_id, version_id)
        return version_out(
            version,
            repos.templates.get(version.template_version_id),
            version_statuses(repos, project_id)[version.number],
            creator_names(repos, [version])[version.created_by],
        )


ParameterChange = TypedDict("ParameterChange", {"parameter": str, "from": Any, "to": Any})


class ParametersEdit(BaseModel):
    """The full parameter set. Unknown keys are rejected by the template validator."""

    model_config = ConfigDict(extra="forbid")

    parameters: dict[str, Any]


class ParametersEdited(BaseModel):
    version: VersionOut
    changed: list[ParameterChange]


def edit_parameters(
    repos: TenantRepositories,
    ctx: RequestContext,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    body: ParametersEdit,
) -> ParametersEdited:
    # Project and version first: another partner's resource answers 404 for every role.
    project = repos.projects.get(project_id)
    source = repos.project_versions.get_for_project(project_id, version_id)
    if not ctx.has_role(Role.CONSULTANT):
        raise NotAuthorized

    # Checked against the schema of the source version's own template version (Req 5.1).
    template = repos.templates.get(source.template_version_id)
    errors = validate_parameters(template.schema_json, body.parameters)
    if errors:
        raise HTTPException(
            status_code=422,
            detail=[{"field": e.path or "parameters", "msg": e.message} for e in errors],
        )

    changes = diff_fields(source.parameters_json, body.parameters)
    if not changes:
        raise HTTPException(
            status_code=422,
            detail=[{"field": "parameters", "msg": "parameters: no parameter changed"}],
        )

    version = repos.project_versions.create(
        project_id,
        template_version_id=source.template_version_id,
        intake_json=source.intake_json,
        parameters_json=body.parameters,
        source_version_id=source.id,
    )
    record(
        repos,
        "version.create",
        "project_version",
        target_id=version.id,
        after={
            "project_id": str(project_id),
            "number": version.number,
            "template_version_id": str(template.id),
            "template_version": template.version,
            "source_version_id": str(source.id),
            "changed": [c.field for c in changes],
        },
    )
    enqueue_generation(repos, ctx, project=project, version=version, template=template)
    return ParametersEdited(
        version=version_out(
            version,
            template,
            version_statuses(repos, project_id)[version.number],
            creator_names(repos, [version])[version.created_by],
        ),
        changed=[{"parameter": c.field, "from": c.old, "to": c.new} for c in changes],
    )


@router.put("/{version_id}/parameters", status_code=201, response_model=ParametersEdited)
def put_parameters(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    body: ParametersEdit,
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> ParametersEdited:
        return edit_parameters(repos, ctx, project_id, version_id, body)

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=201, execute=work)
