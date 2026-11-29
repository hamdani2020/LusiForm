"""Applying the sandbox workers' results (verify, plan, apply, destroy).

Same rules as the generation results: the partner and the plan come from the database, never from
the message; every move is a conditional update, so a repeated or late message changes nothing; a
result naming an object outside the plan's own folder is refused.
"""

from __future__ import annotations

from typing import Any

from lusiform_common import get_logger
from lusiform_common.messages import (
    ApplyFailed,
    ApplyStarted,
    ApplySucceeded,
    PlanFailed,
    PlanReady,
    PlanStarted,
    VerifyFinished,
)
from lusiform_common.sandbox import PLAN_FILE, PLAN_JSON, PLAN_TEXT, sandbox_prefix

from app.audit import record
from app.data.database import TenantRepositories
from app.enums import DeploymentAction

log = get_logger("api.sandbox.results")

UNEXPECTED_PLAN = "The plan produced an unexpected result. Run a new plan."

SANDBOX_RESULTS = (
    VerifyFinished,
    PlanStarted,
    PlanReady,
    PlanFailed,
    ApplyStarted,
    ApplySucceeded,
    ApplyFailed,
)
EXPECTED_KIND: dict[type, str] = {
    VerifyFinished: "verify",
    PlanStarted: "plan",
    PlanReady: "plan",
    PlanFailed: "plan",
    ApplyStarted: "apply",
    ApplySucceeded: "apply",
    ApplyFailed: "apply",
}


def apply_sandbox_result(repos: TenantRepositories, result: Any) -> bool:
    """Apply one result. True when something changed, False for a duplicate."""
    if isinstance(result, VerifyFinished):
        return _verify(repos, result)
    if isinstance(result, PlanStarted):
        return False  # the plan stays `queued` until it is ready or failed
    if isinstance(result, PlanReady):
        return _plan_ready(repos, result)
    if isinstance(result, PlanFailed):
        return _plan_failed(repos, result)
    if isinstance(result, ApplyStarted):
        return _apply_started(repos, result)
    if isinstance(result, ApplySucceeded):
        return _apply_succeeded(repos, result)
    return _apply_failed(repos, result)


def _verify(repos: TenantRepositories, result: VerifyFinished) -> bool:
    account = repos.sandbox_accounts.get(result.job_id)
    column = account.plan_role_status if result.role == "plan" else account.apply_role_status
    if column != "pending":
        return False  # already recorded for this run
    updated = repos.sandbox_accounts.record_role_result(
        account.id, result.role, result.ok, result.reason
    )
    record(
        repos,
        "sandbox.verification_finished",
        "sandbox_account",
        target_id=account.id,
        after={"role": result.role, "ok": result.ok, "status": updated.status},
    )
    return True


def _plan_ready(repos: TenantRepositories, result: PlanReady) -> bool:
    plan = repos.plans.get(result.job_id)
    version = repos.project_versions.get(plan.project_version_id)
    project = repos.projects.get(version.project_id)
    prefix = sandbox_prefix(plan.partner_id, project.id, version.number, plan.id)
    expected = (f"{prefix}{PLAN_FILE}", f"{prefix}{PLAN_TEXT}", f"{prefix}{PLAN_JSON}")
    got = (result.plan_file.key, result.plan_text.key, result.plan_json.key)
    if got != expected:
        log.error("plan result names objects outside the plan's folder", plan_id=str(plan.id))
        return _fail(repos, plan, "INVALID_RESULT", UNEXPECTED_PLAN)
    if not repos.plans.mark_ready(
        plan.id,
        plan_hash=result.plan_hash,
        plan_output_key=result.plan_text.key,
        plan_json_key=result.plan_json.key,
        plan_file_key=result.plan_file.key,
        plan_file_sha256=result.plan_file.sha256,
        state_serial=result.state_serial,
        counts=result.counts.model_dump(),
        terraform_version=result.terraform_version,
    ):
        return False
    # A newer plan makes the older ready plans of the same version and action obsolete.
    superseded = 0
    for other in repos.plans.list_for_version(version.id, DeploymentAction(plan.action)):
        if (
            other.id != plan.id
            and other.status == "ready"
            and repos.plans.mark_superseded(other.id)
        ):
            superseded += 1
    record(
        repos,
        "plan.ready" if plan.action == "apply" else "destroy_plan.ready",
        "deployment_plan",
        target_id=plan.id,
        after={
            "plan_hash": result.plan_hash,
            "state_serial": result.state_serial,
            "counts": result.counts.model_dump(),
            "superseded": superseded,
            "result": "ready",
        },
    )
    return True


def _fail(repos: TenantRepositories, plan: Any, code: str, message: str) -> bool:
    if not repos.plans.mark_failed(plan.id, message):
        return False
    record(
        repos,
        "plan.failed",
        "deployment_plan",
        target_id=plan.id,
        after={"code": code, "result": "failed"},
    )
    return True


def _plan_failed(repos: TenantRepositories, result: PlanFailed) -> bool:
    plan = repos.plans.get(result.job_id)
    return _fail(repos, plan, result.code, result.message)


def _apply_started(repos: TenantRepositories, result: ApplyStarted) -> bool:
    if not repos.deployments.mark_running(result.job_id):
        return False
    deployment = repos.deployments.get(result.job_id)
    record(
        repos,
        "apply.started" if deployment.action == "apply" else "destroy.started",
        "deployment",
        target_id=deployment.id,
        after={"plan_id": str(deployment.plan_id)},
    )
    return True


def _expected_log(repos: TenantRepositories, deployment: Any) -> str:
    plan = repos.plans.get(deployment.plan_id)
    version = repos.project_versions.get(plan.project_version_id)
    project = repos.projects.get(version.project_id)
    return f"{sandbox_prefix(plan.partner_id, project.id, version.number, plan.id)}apply.log"


def _apply_succeeded(repos: TenantRepositories, result: ApplySucceeded) -> bool:
    deployment = repos.deployments.get(result.job_id)
    log_key = result.log.key if result.log else None
    if log_key is not None and log_key != _expected_log(repos, deployment):
        log.error("apply result names a log outside the plan's folder")
        log_key = None
    if not repos.deployments.mark_succeeded(
        deployment.id,
        outputs=result.outputs,
        counts=result.counts.model_dump(),
        log_key=log_key,
        serial_after=result.serial_after,
    ):
        return False
    record(
        repos,
        "apply.succeeded" if deployment.action == "apply" else "destroy.succeeded",
        "deployment",
        target_id=deployment.id,
        after={
            "plan_id": str(deployment.plan_id),
            "counts": result.counts.model_dump(),
            "serial_after": result.serial_after,
            "result": "succeeded",
        },
    )
    return True


def _apply_failed(repos: TenantRepositories, result: ApplyFailed) -> bool:
    deployment = repos.deployments.get(result.job_id)
    log_key = result.log.key if result.log else None
    if log_key is not None and log_key != _expected_log(repos, deployment):
        log_key = None
    if not repos.deployments.mark_failed(
        deployment.id, code=result.code, error=result.message, log_key=log_key
    ):
        return False
    stale = result.code in ("STATE_CHANGED", "PLAN_MISMATCH")
    if stale:
        # The plan can no longer run: the state moved, or the plan is not the approved one.
        repos.plans.mark_stale(deployment.plan_id, 0)
    if result.code == "STATE_CHANGED":
        action = "drift.refused"
    else:
        action = "apply.failed" if deployment.action == "apply" else "destroy.failed"
    record(
        repos,
        action,
        "deployment",
        target_id=deployment.id,
        after={
            "plan_id": str(deployment.plan_id),
            "code": result.code,
            "step": "worker",
            "result": "refused" if stale else "failed",
        },
    )
    return True
