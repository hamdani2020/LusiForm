"""The sandbox functions the agent may call.

Two, and only two: ask for an apply plan (`request_sandbox_plan`), and read a plan's status,
approval status and what it would change (`get_plan`). Nothing here approves, applies or
destroys, and nothing takes an approver, a plan hash, a state serial, an account id or a teardown
flag: the inputs forbid extra fields, so a call that tries to pass one is refused before anything
runs.

`AGENT_FUNCTIONS` is the complete list. A test enumerates it, and a second test checks that no
route or function reachable from it can approve, apply or destroy. Every call is logged with the
project id, user id and parameters, and runs under a context marked `via_agent`, which the
approve, apply and destroy functions refuse (`service.require_human`).

Counts and changes come from the stored plan, so any figure the agent quotes cites a tool result.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import Callable
from typing import Any

from lusiform_common import get_logger
from pydantic import BaseModel, ConfigDict, Field

from app.artifacts import ArtifactReader, ArtifactUnavailable
from app.config import ApiSettings
from app.context import RequestContext
from app.data.database import Database
from app.enums import DeploymentAction
from app.errors import NotFound
from app.sandbox import service
from app.sandbox.service import Refusal

log = get_logger("api.sandbox_functions")


class SandboxPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: uuid.UUID
    version_id: uuid.UUID
    container_image: str = Field(min_length=3, max_length=255)
    container_port: int = Field(default=8080, ge=1, le=65535)
    health_check_path: str = Field(default="/", max_length=200)
    certificate_arn: str = Field(default="", max_length=200)


class PlanRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    plan_id: uuid.UUID


class PlanStatus(BaseModel):
    plan_id: uuid.UUID
    action: str
    status: str
    counts: dict[str, Any] | None
    state_serial: int | None
    approved: bool
    ran: bool
    error: str | None


class PlanExplanation(BaseModel):
    status: PlanStatus
    changes: list[dict[str, Any]]


class FunctionRefused(Exception):  # noqa: N818 - domain name
    """The agent's call was refused. `code` and `message` are safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


def _as_agent(ctx: RequestContext) -> RequestContext:
    return dataclasses.replace(ctx, via_agent=True)


def _log(ctx: RequestContext, name: str, **parameters: Any) -> None:
    log.info(
        "sandbox function",
        function=name,
        user_id=str(ctx.user_id),
        project_id=str(parameters.get("project_id", "")),
        parameters={k: str(v) for k, v in parameters.items() if k != "certificate_arn"},
    )


def _status(repos: Any, plan: Any) -> PlanStatus:
    return PlanStatus(
        plan_id=plan.id,
        action=plan.action,
        status=plan.status,
        counts=plan.counts_json,
        state_serial=plan.state_serial,
        approved=repos.approvals.for_plan(plan.id) is not None,
        ran=repos.deployments.for_plan(plan.id) is not None,
        error=plan.error,
    )


def request_sandbox_plan(
    db: Database, ctx: RequestContext, settings: ApiSettings, args: SandboxPlanInput
) -> PlanStatus:
    """Queue an apply plan. Changes nothing in the sandbox."""
    agent = _as_agent(ctx)
    _log(agent, "request_sandbox_plan", **args.model_dump(mode="json"))
    try:
        with db.tenant(agent) as repos:
            variables = service.parse_variables(
                args.model_dump(exclude={"project_id", "version_id"})
            )
            plan, _ = service.request_plan(
                repos,
                agent,
                settings,
                project_id=args.project_id,
                version_id=args.version_id,
                variables=variables,
                action=DeploymentAction.APPLY,
            )
            return _status(repos, plan)
    except Refusal as exc:
        raise FunctionRefused(exc.code, exc.message) from None


def get_plan(
    db: Database, ctx: RequestContext, store: ArtifactReader, ref: PlanRef
) -> PlanExplanation:
    """The plan's status and each resource it would add, change or remove (addresses only)."""
    _log(ctx, "get_plan", plan_id=ref.plan_id)
    with db.tenant(ctx) as repos:
        plan = repos.plans.get(ref.plan_id)
        status = _status(repos, plan)
        key = plan.plan_json_s3_key
    if not key:
        return PlanExplanation(status=status, changes=[])
    try:
        document = json.loads(store.read(ctx.partner_id, key))
    except (ArtifactUnavailable, ValueError):
        raise NotFound from None
    changes = []
    for item in document.get("resource_changes", []) if isinstance(document, dict) else []:
        actions = [str(a) for a in item.get("change", {}).get("actions", [])]
        if actions and actions not in (["no-op"], ["read"]):
            changes.append({"address": str(item.get("address", "")), "actions": actions})
    return PlanExplanation(status=status, changes=changes)


# The complete list of what the agent can call in the sandbox stage.
AGENT_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "request_sandbox_plan": request_sandbox_plan,
    "get_plan": get_plan,
}
