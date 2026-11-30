"""Sandbox deployment: onboarding, plan, approval, apply and teardown, as plain functions.

These are the only places that create a plan, record an approval or queue an apply or destroy.
Routes call them with the caller's repositories and context; the agent's functions call a small
subset (`request_plan` and reads) and nothing else.

Hard rules kept here, each with a test:

- **No apply or destroy without a matching approval.** `start_run` needs a ready plan, an approval
  row for that plan, and the approval's hash equal to the plan's. The worker checks again.
- **State serial.** Approval and run both compare the sandbox's current serial with the plan's. A
  difference refuses with `STATE_CHANGED` and marks the plan stale. There is no parameter that
  skips it.
- **Approval is a person's act.** The approver is the caller, never a field of the request;
  `require_human` refuses an agent context; the approval policy decides who may approve.
- **Teardown is its own plan and approval.** A destroy plan has `action = destroy`; an apply plan's
  approval cannot start a destroy and the other way round.
- **The external id is never returned** except by `setup_view`, behind a fresh sign-in.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Literal

from lusiform_common import get_logger
from lusiform_common.messages import (
    APPLY_QUEUE,
    PLAN_QUEUE,
    ApplyJob,
    PlanJob,
    StoredObject,
    VerifyJob,
)
from lusiform_common.sandbox import (
    ACCOUNT_ID,
    APPLY_LOG,
    PLAN_FILE,
    ROLE_BASE,
    sandbox_prefix,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import pipeline
from app.audit import record
from app.config import ApiSettings
from app.context import RequestContext
from app.data.database import TenantRepositories
from app.enums import (
    ApprovalPolicy,
    DeploymentAction,
    PlanStatus,
    Role,
    SandboxStatus,
)
from app.errors import NotAuthorized, NotFound
from app.sandbox import policies
from app.sandbox.aws import ExternalIdStore, SandboxAwsError, StateReader

log = get_logger("api.sandbox")

TEMPLATE = "startup"
IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,253}[a-z0-9]$")
HEALTH_PATH = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,200}$")
CERTIFICATE = re.compile(r"^$|^arn:aws:acm:[a-z0-9-]+:\d{12}:certificate/[A-Za-z0-9-]+$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,98}[A-Za-z0-9]$")


class Refusal(Exception):  # noqa: N818 - domain name
    """The request is refused. `code` is machine-readable, `message` is safe to show."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


class StateChanged(Refusal):
    """The sandbox state moved since the plan was made."""

    def __init__(self, plan_id: uuid.UUID, observed: int, planned: int) -> None:
        super().__init__(
            409,
            "STATE_CHANGED",
            "The sandbox changed since this plan was made "
            f"(state serial {planned} is now {observed}). Run a new plan to continue.",
        )
        self.plan_id = plan_id
        self.observed = observed
        self.planned = planned


def require_human(ctx: RequestContext) -> None:
    """Approve, apply and destroy are never done by the agent."""
    if ctx.via_agent or ctx.system:
        raise NotAuthorized


def may_act(ctx: RequestContext) -> bool:
    """Consultants and partner admins request plans and run approved ones."""
    return ctx.has_role(Role.CONSULTANT, Role.PARTNER_ADMIN)


def may_approve(ctx: RequestContext, policy: ApprovalPolicy) -> bool:
    if ctx.via_agent or ctx.system:
        return False
    if policy is ApprovalPolicy.PARTNER_ADMIN:
        return ctx.has_role(Role.PARTNER_ADMIN)
    return ctx.has_role(Role.CONSULTANT, Role.PARTNER_ADMIN)


# -- onboarding -------------------------------------------------------------------------------


def onboard(
    repos: TenantRepositories,
    ctx: RequestContext,
    settings: ApiSettings,
    ids: ExternalIdStore,
    *,
    aws_account_id: str,
    name: str,
    region: str,
    role_base: str,
) -> Any:
    if not ctx.has_role(Role.PARTNER_ADMIN):
        raise NotAuthorized
    if not ACCOUNT_ID.fullmatch(aws_account_id):
        raise Refusal(422, "INVALID_ACCOUNT", "The AWS account id is 12 digits.")
    if not NAME.fullmatch(name):
        raise Refusal(422, "INVALID_NAME", "Give the account a short name (letters and digits).")
    if region not in settings.supported_regions:
        raise Refusal(422, "INVALID_REGION", "That region is not supported.")
    if not ROLE_BASE.fullmatch(role_base):
        raise Refusal(422, "INVALID_ROLE_NAME", "The role name is not valid.")
    if repos.sandbox_accounts.current() is not None:
        raise Refusal(409, "ALREADY_ONBOARDED", "This partner already has a sandbox account.")
    template = repos.templates.newest(TEMPLATE, settings.allowed_template_statuses)
    if template is None:
        raise Refusal(409, "NO_TEMPLATE", "No template version is available.")
    try:
        policies.apply_documents(TEMPLATE, template.version)
        ref = ids.create(ctx.partner_id)
    except (policies.PolicyUnavailable, SandboxAwsError):
        raise Refusal(503, "UNAVAILABLE", "The sandbox could not be set up right now.") from None
    plan_name, apply_name = policies.role_names(role_base)
    account = repos.sandbox_accounts.create(
        aws_account_id=aws_account_id,
        name=name,
        region=region,
        plan_role_arn=policies.role_arn(aws_account_id, plan_name),
        apply_role_arn=policies.role_arn(aws_account_id, apply_name),
        external_id_ref=ref,
        policy_template_version=template.version,
    )
    record(
        repos,
        "sandbox.created",
        "sandbox_account",
        target_id=account.id,
        after={"aws_account_id": aws_account_id, "region": region, "role_base": role_base},
    )
    return account


def setup_view(
    repos: TenantRepositories,
    ctx: RequestContext,
    settings: ApiSettings,
    ids: ExternalIdStore,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """The policies to create in the sandbox account, with the external id in the trust policies.

    The only place the external id leaves the system. It needs a partner admin who signed in
    within `step_up_seconds`; otherwise `REAUTH_REQUIRED` and the app sends them through sign-in
    again. Every view is audited, and the response must not be cached.
    """
    if not ctx.has_role(Role.PARTNER_ADMIN):
        raise NotAuthorized
    when = time.time() if now is None else now
    if ctx.auth_time is None or when - ctx.auth_time > settings.step_up_seconds:
        raise Refusal(401, "REAUTH_REQUIRED", "Sign in again to view the setup details.")
    account = repos.sandbox_accounts.current()
    if account is None:
        raise NotFound
    if not settings.plan_worker_role_arn or not settings.apply_worker_role_arn:
        raise Refusal(503, "UNAVAILABLE", "The worker roles are not configured.")
    try:
        external_id = ids.read(account.external_id_ref)
        apply_docs = policies.apply_documents(TEMPLATE, account.policy_template_version or "")
    except (SandboxAwsError, policies.PolicyUnavailable):
        raise Refusal(503, "UNAVAILABLE", "The setup details could not be read.") from None
    # Derive the read-only subset first, then write the account into both sets.
    plan_docs = policies.for_account(policies.plan_documents(apply_docs), account.aws_account_id)
    apply_docs = policies.for_account(apply_docs, account.aws_account_id)
    plan_trust = policies.trust_policy(
        settings.plan_worker_role_arn, external_id, policies.PLAN_SESSION
    )
    apply_trust = policies.trust_policy(
        settings.apply_worker_role_arn, external_id, policies.APPLY_SESSION
    )
    base = (account.role_arn or "").rsplit("/", 1)[-1].removesuffix("Apply")
    record(repos, "sandbox.setup_viewed", "sandbox_account", target_id=account.id)
    return {
        "plan_role": {
            "name": policies.role_names(base)[0],
            "trust_policy": plan_trust,
            "permission_policies": [{"name": d.name, "policy": d.policy} for d in plan_docs],
        },
        "apply_role": {
            "name": policies.role_names(base)[1],
            "trust_policy": apply_trust,
            "permission_policies": [{"name": d.name, "policy": d.policy} for d in apply_docs],
        },
        "terraform": policies.terraform_snippet(
            base=base,
            plan_trust=plan_trust,
            apply_trust=apply_trust,
            plan_docs=plan_docs,
            apply_docs=apply_docs,
        ),
        "template_version": account.policy_template_version,
    }


def start_verification(repos: TenantRepositories, ctx: RequestContext) -> Any:
    """Ask each worker to assume its role. The account is `verified` when both succeed."""
    if not ctx.has_role(Role.PARTNER_ADMIN):
        raise NotAuthorized
    account = repos.sandbox_accounts.current()
    if account is None:
        raise NotFound
    repos.sandbox_accounts.reset_verification(account.id)
    targets: list[tuple[Literal["plan", "apply"], str | None, str]] = [
        ("plan", account.plan_role_arn, PLAN_QUEUE),
        ("apply", account.role_arn, APPLY_QUEUE),
    ]
    for role, arn, queue in targets:
        message = VerifyJob(
            job_id=account.id,
            partner_id=ctx.partner_id,
            role=role,
            account_id=account.aws_account_id,
            role_arn=arn or "",
            region=account.region or "us-east-1",
        )
        repos.outbox.add_message(queue, json.loads(message.model_dump_json()))
    record(repos, "sandbox.verification_requested", "sandbox_account", target_id=account.id)
    return repos.sandbox_accounts.get(account.id)


def set_approval_policy(
    repos: TenantRepositories, ctx: RequestContext, policy: ApprovalPolicy
) -> ApprovalPolicy:
    if not ctx.has_role(Role.PARTNER_ADMIN):
        raise NotAuthorized
    before = repos.partner_settings.set_approval_policy(policy)
    record(
        repos,
        "approval_policy.changed",
        "partner",
        target_id=ctx.partner_id,
        before={"approval_policy": before.value},
        after={"approval_policy": policy.value},
    )
    return policy


# -- plans ------------------------------------------------------------------------------------


class PlanVariables(BaseModel):
    """The deploy-time settings a consultant gives for a sandbox plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    container_image: str = Field(min_length=3, max_length=255)
    container_port: int = Field(default=8080, ge=1, le=65535)
    health_check_path: str = Field(default="/", max_length=200)
    certificate_arn: str = Field(default="", max_length=200)

    def checked(self) -> dict[str, str | int | bool]:
        if not IMAGE.fullmatch(self.container_image):
            raise Refusal(422, "INVALID_IMAGE", "The container image reference is not valid.")
        if not HEALTH_PATH.fullmatch(self.health_check_path):
            raise Refusal(422, "INVALID_HEALTH_PATH", "The health check path is not valid.")
        if not CERTIFICATE.fullmatch(self.certificate_arn):
            raise Refusal(422, "INVALID_CERTIFICATE", "The certificate ARN is not valid.")
        return {
            "container_image": self.container_image,
            "container_port": self.container_port,
            "health_check_path": self.health_check_path,
            "certificate_arn": self.certificate_arn,
            # A sandbox must be removable, so teardown works without a manual step first.
            "deletion_protection": False,
            "skip_final_snapshot": True,
        }


def _live_version(repos: TenantRepositories, version_id: uuid.UUID) -> bool:
    """Whether the newest successful deployment of the version is an apply."""
    history = repos.deployments.successful_for_version(version_id)
    return bool(history) and history[-1][1] == DeploymentAction.APPLY.value


def request_plan(
    repos: TenantRepositories,
    ctx: RequestContext,
    settings: ApiSettings,
    *,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    variables: PlanVariables | None,
    action: DeploymentAction,
) -> tuple[Any, bool]:
    """Queue a plan (or a destroy plan) for a version. Returns `(plan, created)`.

    A person or the agent may call this: it changes nothing in the sandbox. It needs the export
    gate (Terraform gate and diagram parity), a verified sandbox, and a policy that covers the
    version's template.
    """
    project = repos.projects.get(project_id)
    version = repos.project_versions.get_for_project(project_id, version_id)
    if not may_act(ctx) and not ctx.via_agent:
        raise NotAuthorized
    if ctx.via_agent and not ctx.has_role(Role.CONSULTANT, Role.PARTNER_ADMIN):
        raise NotAuthorized
    allowed, reasons = pipeline.export_allowed(repos, version.id)
    if not allowed:
        raise Refusal(
            409, "EXPORT_BLOCKED", "A sandbox plan needs a validated version: " + "; ".join(reasons)
        )
    account = repos.sandbox_accounts.current()
    if account is None or account.status != SandboxStatus.VERIFIED.value:
        raise Refusal(409, "SANDBOX_NOT_VERIFIED", "Connect and verify the sandbox account first.")
    template = repos.templates.get(version.template_version_id)
    try:
        needed = policies.apply_documents(template.template_id, template.version)
        have = policies.apply_documents(template.template_id, account.policy_template_version or "")
    except policies.PolicyUnavailable:
        raise Refusal(
            409, "POLICY_OUTDATED", "The sandbox policy does not cover this template."
        ) from None
    if [d.policy for d in needed] != [d.policy for d in have]:
        raise Refusal(
            409,
            "POLICY_OUTDATED",
            f"This version needs the sandbox policy for template {template.version}. "
            "Update the roles in the sandbox account and verify again.",
        )

    if action is DeploymentAction.DESTROY:
        if not _live_version(repos, version.id):
            raise Refusal(
                409, "NOTHING_TO_TEAR_DOWN", "This version has nothing deployed to remove."
            )
        applied = [
            d for d, a in repos.deployments.successful_for_version(version.id) if a == "apply"
        ]
        source = repos.plans.get(applied[-1].plan_id)
        merged = dict(source.variables_json)
    else:
        if variables is None:
            raise Refusal(422, "VARIABLES_REQUIRED", "Give the container image to deploy.")
        merged = variables.checked()

    manifests = repos.artifacts.list_for_version(version.id, pipeline.KIND_MANIFEST)
    if not manifests:
        raise Refusal(409, "NOT_GENERATED", "The version has no generated project yet.")
    plan, created = repos.plans.request(version.id, account.id, action, merged)
    if created:
        message = PlanJob(
            job_id=plan.id,
            partner_id=ctx.partner_id,
            project_id=project.id,
            version_id=version.id,
            version_number=version.number,
            action=action.value,
            template=template.template_id,
            template_version=template.version,
            region=project.region,
            account_id=account.aws_account_id,
            role_arn=account.plan_role_arn or "",
            manifest_sha256=manifests[-1].sha256,
            variables=merged,
        )
        repos.outbox.add_message(PLAN_QUEUE, json.loads(message.model_dump_json()))
        record(
            repos,
            "plan.requested" if action is DeploymentAction.APPLY else "destroy_plan.requested",
            "deployment_plan",
            target_id=plan.id,
            after={"version_id": str(version.id), "version_number": version.number},
        )
    return plan, created


# -- state serial -----------------------------------------------------------------------------


def check_state(
    repos: TenantRepositories, state: StateReader, plan: Any, project_id: uuid.UUID, number: int
) -> None:
    """Raise `StateChanged` unless the sandbox state serial still equals the plan's."""
    try:
        observed = state.serial(plan.partner_id, project_id, number)
    except SandboxAwsError:
        raise Refusal(
            503, "STATE_UNAVAILABLE", "The sandbox state could not be checked right now."
        ) from None
    if observed != plan.state_serial:
        raise StateChanged(plan.id, observed, plan.state_serial)


def record_drift(repos: TenantRepositories, error: StateChanged, *, step: str) -> None:
    """Persist the refusal: the plan becomes stale and the refusal is audited. Call this in its
    own transaction, after the one that refused (a refusal rolls its transaction back)."""
    if repos.plans.mark_stale(error.plan_id, error.observed):
        record(
            repos,
            "drift.refused",
            "deployment_plan",
            target_id=error.plan_id,
            after={
                "step": step,
                "planned_serial": error.planned,
                "observed_serial": error.observed,
                "result": "refused",
            },
        )


def _plan_context(repos: TenantRepositories, plan_id: uuid.UUID) -> tuple[Any, Any, Any]:
    plan = repos.plans.get(plan_id)
    version = repos.project_versions.get(plan.project_version_id)
    project = repos.projects.get(version.project_id)
    return plan, version, project


# -- approval ---------------------------------------------------------------------------------


def approve(
    repos: TenantRepositories,
    ctx: RequestContext,
    state: StateReader,
    *,
    plan_id: uuid.UUID,
    plan_hash: str,
) -> Any:
    """Record the caller's approval of this plan's hash. Approval is not apply."""
    plan, version, project = _plan_context(repos, plan_id)  # 404 for another partner's plan
    require_human(ctx)
    if not may_approve(ctx, repos.partner_settings.approval_policy()):
        raise NotAuthorized
    if plan.status != PlanStatus.READY.value:
        raise Refusal(
            409,
            "PLAN_NOT_READY" if plan.status == PlanStatus.QUEUED.value else "PLAN_NOT_CURRENT",
            "Only a ready plan can be approved. Run a new plan.",
        )
    if plan_hash != plan.plan_hash:
        raise Refusal(409, "HASH_MISMATCH", "The plan hash you approved is not this plan's hash.")
    if repos.approvals.for_plan(plan.id) is not None:
        raise Refusal(409, "ALREADY_APPROVED", "This plan is already approved.")
    check_state(repos, state, plan, project.id, version.number)
    approval = repos.approvals.approve(plan)
    record(
        repos,
        "plan.approved" if plan.action == "apply" else "destroy_plan.approved",
        "deployment_plan",
        target_id=plan.id,
        after={
            "plan_hash": plan.plan_hash,
            "approver": str(ctx.user_id),
            "action": plan.action,
            "result": "approved",
        },
    )
    return approval


# -- apply and destroy ------------------------------------------------------------------------


def start_run(
    repos: TenantRepositories,
    ctx: RequestContext,
    state: StateReader,
    *,
    plan_id: uuid.UUID,
    action: DeploymentAction,
) -> Any:
    """Queue the apply (or destroy) of an approved plan. Returns the deployment row.

    The plan's action must match: an apply plan is only ever applied and a destroy plan only
    ever destroyed, each with its own approval.
    """
    plan, version, project = _plan_context(repos, plan_id)
    require_human(ctx)
    if not may_act(ctx):
        raise NotAuthorized
    if plan.action != action.value:
        raise Refusal(409, "WRONG_PLAN_KIND", f"This is not a {action.value} plan.")
    if plan.status != PlanStatus.READY.value or plan.plan_hash is None:
        raise Refusal(
            409, "PLAN_NOT_CURRENT", "Only a current, ready plan can run. Run a new plan."
        )
    approval = repos.approvals.for_plan(plan.id)
    if approval is None or approval.plan_hash != plan.plan_hash:
        raise Refusal(409, "NOT_APPROVED", "This plan has not been approved.")
    allowed, reasons = pipeline.export_allowed(repos, version.id)
    if not allowed:
        raise Refusal(
            409, "EXPORT_BLOCKED", "The version no longer passes its checks: " + "; ".join(reasons)
        )
    account = repos.sandbox_accounts.get(plan.sandbox_account_id)
    if account.status != SandboxStatus.VERIFIED.value:
        raise Refusal(409, "SANDBOX_NOT_VERIFIED", "The sandbox account is not verified.")
    if repos.deployments.for_plan(plan.id) is not None:
        raise Refusal(409, "ALREADY_RUN", "This plan has already been run. Run a new plan.")
    check_state(repos, state, plan, project.id, version.number)

    template = repos.templates.get(version.template_version_id)
    manifests = repos.artifacts.list_for_version(version.id, pipeline.KIND_MANIFEST)
    prefix = sandbox_prefix(ctx.partner_id, project.id, version.number, plan.id)
    deployment = repos.deployments.create(plan.id, action)
    message = ApplyJob(
        job_id=deployment.id,
        plan_id=plan.id,
        partner_id=ctx.partner_id,
        project_id=project.id,
        version_id=version.id,
        version_number=version.number,
        action=action.value,
        template=template.template_id,
        template_version=template.version,
        region=project.region,
        account_id=account.aws_account_id,
        role_arn=account.role_arn,
        manifest_sha256=manifests[-1].sha256,
        variables=dict(plan.variables_json),
        approved_plan_hash=approval.plan_hash,
        state_serial=plan.state_serial,
        plan_file=StoredObject(key=f"{prefix}{PLAN_FILE}", sha256=plan.plan_file_sha256),
    )
    repos.outbox.add_message(APPLY_QUEUE, json.loads(message.model_dump_json()))
    record(
        repos,
        "apply.requested" if action is DeploymentAction.APPLY else "destroy.requested",
        "deployment",
        target_id=deployment.id,
        after={
            "plan_id": str(plan.id),
            "plan_hash": plan.plan_hash,
            "actor": str(ctx.user_id),
            "result": "queued",
        },
    )
    return deployment


def log_key(partner_id: uuid.UUID, project_id: uuid.UUID, number: int, plan_id: uuid.UUID) -> str:
    return f"{sandbox_prefix(partner_id, project_id, number, plan_id)}{APPLY_LOG}"


def parse_variables(raw: dict[str, Any]) -> PlanVariables:
    try:
        return PlanVariables.model_validate(raw)
    except ValidationError:
        raise Refusal(422, "INVALID_VARIABLES", "The deploy settings are not valid.") from None
