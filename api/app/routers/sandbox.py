"""Sandbox deployment endpoints (stage 7): the account, plans, approval, apply, destroy.

Every write here goes through `app.sandbox.service`, which holds the rules. The routes only
translate: a `Refusal` becomes a response with `{"code", "message"}`; a changed state serial
(`STATE_CHANGED`) is recorded in a second transaction (the refusing one rolls back) and answered
with 409. No route skips, overrides or revokes any check, and none takes an approver, a hash to
trust, or a state serial from the caller.

- `/api/admin/sandbox-accounts*` (partner admin): connect, verify, setup details, approval policy.
- `/api/projects/{p}/versions/{v}/sandbox*` (consultant): request a plan or a teardown plan, and
  the version's summary.
- `/api/sandbox/plans/{id}*`: read a plan, approve it, run it (apply or destroy).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from lusiform_common.sandbox import scrub_text
from pydantic import BaseModel, ConfigDict, Field

from app.artifacts import ArtifactReader, ArtifactUnavailable, get_artifact_store
from app.config import ApiSettings, get_settings
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import ApprovalPolicy, DeploymentAction, Role
from app.errors import NotAuthorized, NotFound
from app.idempotency import run_idempotent
from app.routers.projects import IdempotencyKeyHeader
from app.sandbox import service
from app.sandbox.aws import (
    ExternalIdStore,
    StateReader,
    get_external_ids,
    get_state_reader,
)
from app.sandbox.service import Refusal, StateChanged

DbDep = Annotated[Database, Depends(get_database)]
CtxDep = Annotated[RequestContext, Depends(get_request_context)]
SettingsDep = Annotated[ApiSettings, Depends(get_settings)]
StateDep = Annotated[StateReader, Depends(get_state_reader)]
IdsDep = Annotated[ExternalIdStore, Depends(get_external_ids)]
StoreDep = Annotated[ArtifactReader, Depends(get_artifact_store)]

admin = APIRouter(prefix="/api/admin", dependencies=[Depends(get_request_context)])
version_router = APIRouter(
    prefix="/api/projects/{project_id}/versions/{version_id}/sandbox",
    dependencies=[Depends(get_request_context)],
)
plans_router = APIRouter(prefix="/api/sandbox/plans", dependencies=[Depends(get_request_context)])

MAX_TEXT_BYTES = 2_000_000
LOG_TAIL_BYTES = 64_000
NO_STORE = {"Cache-Control": "no-store"}


def refused(exc: Refusal) -> HTTPException:
    return HTTPException(
        status_code=exc.status,
        detail={"code": exc.code, "message": exc.message},
        headers=NO_STORE if exc.status == 401 else None,
    )


# -- models -----------------------------------------------------------------------------------


class AccountOut(BaseModel):
    id: uuid.UUID
    name: str | None
    aws_account_id: str
    region: str | None
    status: str
    plan_role_status: str
    apply_role_status: str
    plan_role_arn: str | None
    apply_role_arn: str
    policy_template_version: str | None
    verified_at: datetime | None
    failure_reason: str | None
    approval_policy: str


class OnboardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aws_account_id: str = Field(min_length=12, max_length=12)
    name: str = Field(min_length=2, max_length=100)
    region: str = Field(min_length=9, max_length=30)
    role_base: str = Field(default="LusiformSandbox", min_length=1, max_length=48)


class PolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_policy: ApprovalPolicy


class PlanChange(BaseModel):
    address: str
    actions: list[str]


class ApprovalOut(BaseModel):
    approved_by: uuid.UUID
    approver_name: str | None
    approved_at: datetime
    plan_hash: str


class DeploymentOut(BaseModel):
    id: uuid.UUID
    action: str
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    error_code: str | None
    error: str | None
    counts: dict[str, Any] | None
    outputs: dict[str, Any] | None


class PlanOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    action: str
    status: str
    plan_hash: str | None
    state_serial: int | None
    stale_serial: int | None
    counts: dict[str, Any] | None
    terraform_version: str | None
    error: str | None
    created_at: datetime
    approval: ApprovalOut | None
    deployment: DeploymentOut | None
    can_approve: bool
    can_run: bool


class SummaryOut(BaseModel):
    account: AccountOut | None
    apply_plan: PlanOut | None
    destroy_plan: PlanOut | None
    live: bool


class PlanRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container_image: str = Field(min_length=3, max_length=255)
    container_port: int = Field(default=8080, ge=1, le=65535)
    health_check_path: str = Field(default="/", max_length=200)
    certificate_arn: str = Field(default="", max_length=200)


class ApproveIn(BaseModel):
    """The hash the person looked at. It must equal the plan's own; it is never trusted."""

    model_config = ConfigDict(extra="forbid")

    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class SetupOut(BaseModel):
    plan_role: dict[str, Any]
    apply_role: dict[str, Any]
    terraform: str
    template_version: str | None


def account_out(repos: TenantRepositories, account: Any) -> AccountOut:
    return AccountOut(
        id=account.id,
        name=account.name,
        aws_account_id=account.aws_account_id,
        region=account.region,
        status=account.status,
        plan_role_status=account.plan_role_status,
        apply_role_status=account.apply_role_status,
        plan_role_arn=account.plan_role_arn,
        apply_role_arn=account.role_arn,
        policy_template_version=account.policy_template_version,
        verified_at=account.verified_at,
        failure_reason=account.failure_reason,
        approval_policy=repos.partner_settings.approval_policy().value,
    )


def plan_out(repos: TenantRepositories, ctx: RequestContext, plan: Any) -> PlanOut:
    approval = repos.approvals.for_plan(plan.id)
    deployment = repos.deployments.for_plan(plan.id)
    approval_out = None
    if approval is not None:
        try:
            name = repos.users.get(approval.approved_by).display_name
        except NotFound:
            name = None
        approval_out = ApprovalOut(
            approved_by=approval.approved_by,
            approver_name=name,
            approved_at=approval.approved_at,
            plan_hash=approval.plan_hash,
        )
    ready = plan.status == "ready"
    policy = repos.partner_settings.approval_policy()
    return PlanOut(
        id=plan.id,
        version_id=plan.project_version_id,
        action=plan.action,
        status=plan.status,
        plan_hash=plan.plan_hash,
        state_serial=plan.state_serial,
        stale_serial=plan.stale_serial,
        counts=plan.counts_json,
        terraform_version=plan.terraform_version,
        error=plan.error,
        created_at=plan.created_at,
        approval=approval_out,
        deployment=(
            DeploymentOut(
                id=deployment.id,
                action=deployment.action,
                status=deployment.status,
                started_at=deployment.started_at,
                finished_at=deployment.finished_at,
                created_at=deployment.created_at,
                error_code=deployment.error_code,
                error=deployment.error,
                counts=deployment.counts_json,
                outputs=deployment.outputs_json,
            )
            if deployment
            else None
        ),
        can_approve=ready and approval is None and service.may_approve(ctx, policy),
        can_run=(ready and approval is not None and deployment is None and service.may_act(ctx)),
    )


# -- admin: the account -----------------------------------------------------------------------


def _partner_admin(ctx: RequestContext) -> None:
    if not ctx.has_role(Role.PARTNER_ADMIN):
        raise NotAuthorized


@admin.post("/sandbox-accounts", status_code=201)
def connect_account(
    request: Request,
    body: OnboardIn,
    ctx: CtxDep,
    db: DbDep,
    settings: SettingsDep,
    ids: IdsDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    _partner_admin(ctx)

    def work(repos: TenantRepositories) -> AccountOut:
        try:
            account = service.onboard(repos, ctx, settings, ids, **body.model_dump())
        except Refusal as exc:
            raise refused(exc) from None
        return account_out(repos, account)

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=201, execute=work)


@admin.get("/sandbox-accounts")
def get_account(ctx: CtxDep, db: DbDep) -> AccountOut | None:
    _partner_admin(ctx)
    with db.tenant(ctx) as repos:
        account = repos.sandbox_accounts.current()
        return account_out(repos, account) if account else None


@admin.post("/sandbox-accounts/verify", status_code=202)
def verify_account(
    request: Request,
    ctx: CtxDep,
    db: DbDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    _partner_admin(ctx)

    def work(repos: TenantRepositories) -> AccountOut:
        try:
            account = service.start_verification(repos, ctx)
        except Refusal as exc:
            raise refused(exc) from None
        return account_out(repos, account)

    return run_idempotent(request, ctx, db, idempotency_key, None, status_code=202, execute=work)


@admin.get("/sandbox-accounts/setup")
def get_setup(
    ctx: CtxDep, db: DbDep, settings: SettingsDep, ids: IdsDep, response: Response
) -> SetupOut:
    """The roles to create, with the external id. Needs a sign-in within the last five minutes."""
    _partner_admin(ctx)
    response.headers["Cache-Control"] = "no-store"
    try:
        with db.tenant(ctx) as repos:
            view = service.setup_view(repos, ctx, settings, ids)
    except Refusal as exc:
        raise refused(exc) from None
    return SetupOut(**view)


@admin.get("/live-resources")
def live_resources(ctx: CtxDep, db: DbDep) -> dict[str, Any]:
    """The partner's latest daily report of what is still deployed in its sandbox."""
    _partner_admin(ctx)
    with db.tenant(ctx) as repos:
        report = repos.live_reports.latest()
        if report is None:
            return {"generated_at": None, "live": [], "count": 0}
        return dict(report.report_json)


@admin.put("/approval-policy")
def put_approval_policy(body: PolicyIn, request: Request, ctx: CtxDep, db: DbDep) -> dict[str, str]:
    _partner_admin(ctx)
    try:
        with db.tenant(ctx) as repos:
            policy = service.set_approval_policy(repos, ctx, body.approval_policy)
    except Refusal as exc:
        raise refused(exc) from None
    return {"approval_policy": policy.value}


# -- the version's sandbox --------------------------------------------------------------------


@version_router.get("")
def version_summary(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, state: StateDep
) -> SummaryOut:
    """The Sandbox stage's state. Opening it also checks every ready plan against the sandbox's
    current state serial: a plan the sandbox has moved past is marked stale and audited here, so
    the stage never shows a stale plan as ready."""
    drifted: list[StateChanged] = []
    with db.tenant(ctx) as repos:
        repos.projects.get(project_id)
        version = repos.project_versions.get_for_project(project_id, version_id)
        for action in (DeploymentAction.APPLY, DeploymentAction.DESTROY):
            plan = repos.plans.latest(version.id, action)
            if plan is not None and plan.status == "ready":
                try:
                    service.check_state(repos, state, plan, project_id, version.number)
                except StateChanged as exc:
                    drifted.append(exc)
                except Refusal:
                    pass  # the state cannot be read right now: show the plan as it is
    if drifted:
        with db.tenant(ctx) as repos:
            for change in drifted:
                service.record_drift(repos, change, step="open")
    with db.tenant(ctx) as repos:
        account = repos.sandbox_accounts.current()
        apply_plan = repos.plans.latest(version.id, DeploymentAction.APPLY)
        destroy_plan = repos.plans.latest(version.id, DeploymentAction.DESTROY)
        history = repos.deployments.successful_for_version(version.id)
        return SummaryOut(
            account=account_out(repos, account) if account else None,
            apply_plan=plan_out(repos, ctx, apply_plan) if apply_plan else None,
            destroy_plan=plan_out(repos, ctx, destroy_plan) if destroy_plan else None,
            live=bool(history) and history[-1][1] == "apply",
        )


def _request(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: RequestContext,
    db: Database,
    settings: ApiSettings,
    variables: PlanRequestIn | None,
    action: DeploymentAction,
    key: str | None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> PlanOut:
        try:
            parsed = (
                service.parse_variables(variables.model_dump()) if variables is not None else None
            )
            plan, _ = service.request_plan(
                repos,
                ctx,
                settings,
                project_id=project_id,
                version_id=version_id,
                variables=parsed,
                action=action,
            )
        except Refusal as exc:
            raise refused(exc) from None
        return plan_out(repos, ctx, plan)

    return run_idempotent(request, ctx, db, key, variables, status_code=202, execute=work)


@version_router.post("/plans", status_code=202)
def request_plan(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    body: PlanRequestIn,
    ctx: CtxDep,
    db: DbDep,
    settings: SettingsDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    return _request(
        request,
        project_id,
        version_id,
        ctx,
        db,
        settings,
        body,
        DeploymentAction.APPLY,
        idempotency_key,
    )


@version_router.post("/teardown-plans", status_code=202)
def request_teardown_plan(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    settings: SettingsDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    return _request(
        request,
        project_id,
        version_id,
        ctx,
        db,
        settings,
        None,
        DeploymentAction.DESTROY,
        idempotency_key,
    )


# -- one plan ---------------------------------------------------------------------------------


@plans_router.get("/{plan_id}")
def get_plan(plan_id: uuid.UUID, ctx: CtxDep, db: DbDep) -> PlanOut:
    with db.tenant(ctx) as repos:
        return plan_out(repos, ctx, repos.plans.get(plan_id))


def _plan_object(
    plan_id: uuid.UUID, ctx: RequestContext, db: Database, which: Literal["text", "json", "log"]
) -> tuple[uuid.UUID, str | None]:
    with db.tenant(ctx) as repos:
        plan = repos.plans.get(plan_id)
        if which == "text":
            return ctx.partner_id, plan.plan_output_s3_key
        if which == "json":
            return ctx.partner_id, plan.plan_json_s3_key
        deployment = repos.deployments.for_plan(plan.id)
        return ctx.partner_id, deployment.log_s3_key if deployment else None


@plans_router.get("/{plan_id}/text")
def plan_text(plan_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: StoreDep) -> Response:
    """The plan as Terraform printed it, with sensitive values already removed by the worker."""
    partner, key = _plan_object(plan_id, ctx, db, "text")
    if not key:
        raise NotFound
    try:
        body = store.read(partner, key)
    except ArtifactUnavailable:
        raise HTTPException(503, "The plan could not be read right now.") from None
    text = body[:MAX_TEXT_BYTES].decode("utf-8", errors="replace")
    return Response(content=text, media_type="text/plain; charset=utf-8", headers=NO_STORE)


@plans_router.get("/{plan_id}/changes")
def plan_changes(plan_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: StoreDep) -> list[PlanChange]:
    """Each resource the plan touches and what it does. Addresses and actions only."""
    import json

    partner, key = _plan_object(plan_id, ctx, db, "json")
    if not key:
        raise NotFound
    try:
        document = json.loads(store.read(partner, key))
    except ArtifactUnavailable:
        raise HTTPException(503, "The plan could not be read right now.") from None
    except ValueError:
        raise HTTPException(503, "The plan could not be read right now.") from None
    changes = []
    for item in document.get("resource_changes", []) if isinstance(document, dict) else []:
        actions = [str(a) for a in item.get("change", {}).get("actions", [])]
        if actions and actions != ["no-op"] and actions != ["read"]:
            changes.append(PlanChange(address=str(item.get("address", "")), actions=actions))
    return changes


@plans_router.get("/{plan_id}/drift")
def plan_drift(plan_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: StoreDep) -> list[PlanChange]:
    """Resources Terraform found changed outside Lusiform when it refreshed (the plan's
    `resource_drift`), as addresses and actions only. Empty when the plan shows none."""
    import json

    partner, key = _plan_object(plan_id, ctx, db, "json")
    if not key:
        raise NotFound
    try:
        document = json.loads(store.read(partner, key))
    except (ArtifactUnavailable, ValueError):
        raise HTTPException(503, "The plan could not be read right now.") from None
    items = document.get("resource_drift", []) if isinstance(document, dict) else []
    return [
        PlanChange(
            address=str(i.get("address", "")),
            actions=[str(a) for a in i.get("change", {}).get("actions", [])],
        )
        for i in items
    ]


@plans_router.post("/{plan_id}/approvals", status_code=201)
def approve_plan(
    plan_id: uuid.UUID,
    body: ApproveIn,
    request: Request,
    ctx: CtxDep,
    db: DbDep,
    state: StateDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    """Record the caller's approval. This does not apply anything."""

    def work(repos: TenantRepositories) -> PlanOut:
        service.approve(repos, ctx, state, plan_id=plan_id, plan_hash=body.plan_hash)
        return plan_out(repos, ctx, repos.plans.get(plan_id))

    return _guarded(request, ctx, db, idempotency_key, body, work, plan_id, "approve", 201)


def _guarded(
    request: Request,
    ctx: RequestContext,
    db: Database,
    key: str | None,
    body: BaseModel | None,
    work: Any,
    plan_id: uuid.UUID,
    step: str,
    status_code: int,
) -> JSONResponse:
    try:
        return run_idempotent(request, ctx, db, key, body, status_code=status_code, execute=work)
    except StateChanged as exc:
        # The refusing transaction rolled back. Record the stale plan and the refusal now.
        with db.tenant(ctx) as repos:
            service.record_drift(repos, exc, step=step)
        raise refused(exc) from None
    except Refusal as exc:
        raise refused(exc) from None


def _run(
    plan_id: uuid.UUID,
    action: DeploymentAction,
    request: Request,
    ctx: RequestContext,
    db: Database,
    state: StateReader,
    key: str | None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> PlanOut:
        service.start_run(repos, ctx, state, plan_id=plan_id, action=action)
        return plan_out(repos, ctx, repos.plans.get(plan_id))

    return _guarded(request, ctx, db, key, None, work, plan_id, action.value, 202)


@plans_router.post("/{plan_id}/apply", status_code=202)
def apply_plan(
    plan_id: uuid.UUID,
    request: Request,
    ctx: CtxDep,
    db: DbDep,
    state: StateDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    """Run an approved apply plan. Takes no body: there is nothing to override."""
    return _run(plan_id, DeploymentAction.APPLY, request, ctx, db, state, idempotency_key)


@plans_router.post("/{plan_id}/destroy", status_code=202)
def destroy_plan(
    plan_id: uuid.UUID,
    request: Request,
    ctx: CtxDep,
    db: DbDep,
    state: StateDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    """Run an approved teardown plan, with its own approval."""
    return _run(plan_id, DeploymentAction.DESTROY, request, ctx, db, state, idempotency_key)


@plans_router.get("/{plan_id}/log")
def deployment_log(plan_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: StoreDep) -> Response:
    """The tail of the run log. The worker removed sensitive values; they are scrubbed again."""
    partner, key = _plan_object(plan_id, ctx, db, "log")
    if not key:
        raise NotFound
    try:
        body = store.read(partner, key)
    except ArtifactUnavailable:
        raise HTTPException(503, "The log could not be read right now.") from None
    text = scrub_text(body[-LOG_TAIL_BYTES:].decode("utf-8", errors="replace"), [])
    return Response(content=text, media_type="text/plain; charset=utf-8", headers=NO_STORE)
