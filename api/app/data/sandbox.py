"""Repositories for sandbox deployment: the account, plans, approvals, deployments, settings.

Every query is built from `_scoped()`, so one partner never sees another's rows.

Plans, approvals and deployments only move forward:

- a plan is `queued` until the plan worker reports, then `ready` (its hash, serial, files and
  counts are written once, and a trigger refuses to change them) or `failed`; a ready plan may go
  `stale` or `superseded`, nothing else. Each move is a conditional `UPDATE`, so a repeated or late
  message changes nothing.
- an approval is append-only (the database refuses UPDATE and DELETE) and there is one per plan.
  This repository has no method that updates or deletes one, and none that revokes.
- a deployment (apply or destroy run) is unique per plan, so a plan runs at most once.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult

from app.data.base import IdRepository, TenantRepository
from app.data.models import (
    Deployment,
    DeploymentPlan,
    LiveResourceReport,
    PartnerSetting,
    PlanApproval,
    Project,
    ProjectVersion,
    SandboxAccount,
)
from app.enums import (
    ApprovalPolicy,
    DeploymentAction,
    JobStatus,
    PlanStatus,
    RoleStatus,
    SandboxStatus,
)
from app.errors import NotFound


class SandboxAccountRepository(IdRepository[SandboxAccount]):
    """The partner's one sandbox account."""

    model = SandboxAccount

    def current(self) -> SandboxAccount | None:
        return self._session.execute(self._scoped()).scalar_one_or_none()

    def create(
        self,
        *,
        aws_account_id: str,
        name: str,
        region: str,
        plan_role_arn: str,
        apply_role_arn: str,
        external_id_ref: str,
        policy_template_version: str,
    ) -> SandboxAccount:
        return self._add(
            aws_account_id=aws_account_id,
            name=name,
            region=region,
            plan_role_arn=plan_role_arn,
            role_arn=apply_role_arn,
            external_id_ref=external_id_ref,
            policy_template_version=policy_template_version,
            status=SandboxStatus.PENDING.value,
        )

    def reset_verification(self, account_id: uuid.UUID) -> None:
        """Back to pending before a new verification run."""
        self._set(
            account_id,
            status=SandboxStatus.PENDING.value,
            plan_role_status=RoleStatus.PENDING.value,
            apply_role_status=RoleStatus.PENDING.value,
            verified_at=None,
            failure_reason=None,
        )

    def record_role_result(
        self, account_id: uuid.UUID, role: str, ok: bool, reason: str | None
    ) -> SandboxAccount:
        """Store one role's check, then derive the account status: verified only when both roles
        are, failed as soon as either is."""
        column = "plan_role_status" if role == "plan" else "apply_role_status"
        self._set(
            account_id,
            **{column: (RoleStatus.VERIFIED if ok else RoleStatus.FAILED).value},
        )
        account = self.get(account_id)
        both = (account.plan_role_status, account.apply_role_status)
        if RoleStatus.FAILED.value in both:
            self._set(
                account_id,
                status=SandboxStatus.FAILED.value,
                verified_at=None,
                failure_reason=(reason or "The role could not be assumed.")[:200],
            )
        elif both == (RoleStatus.VERIFIED.value, RoleStatus.VERIFIED.value):
            self._set(
                account_id,
                status=SandboxStatus.VERIFIED.value,
                verified_at=datetime.now(UTC),
                failure_reason=None,
            )
        return self.get(account_id)

    def _set(self, account_id: uuid.UUID, **values: Any) -> None:
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(SandboxAccount)
                .where(
                    SandboxAccount.id == account_id,
                    SandboxAccount.partner_id == self._ctx.partner_id,
                )
                .values(**values)
            ),
        )
        if result.rowcount == 0:
            raise NotFound
        self._session.expire_all()


class PartnerSettingsRepository(TenantRepository[PartnerSetting]):
    model = PartnerSetting

    def approval_policy(self) -> ApprovalPolicy:
        row = self._session.execute(self._scoped()).scalar_one_or_none()
        return ApprovalPolicy(row.approval_policy) if row else ApprovalPolicy.ANY_CONSULTANT

    def set_approval_policy(self, policy: ApprovalPolicy) -> ApprovalPolicy:
        """Returns the policy that was in force before the change."""
        before = self.approval_policy()
        stmt = (
            pg_insert(PartnerSetting)
            .values(
                partner_id=self._ctx.partner_id,
                approval_policy=policy.value,
                updated_by=self._ctx.user_id,
            )
            .on_conflict_do_update(
                index_elements=[PartnerSetting.partner_id],
                set_={
                    "approval_policy": policy.value,
                    "updated_by": self._ctx.user_id,
                    "updated_at": datetime.now(UTC),
                },
            )
        )
        self._session.execute(stmt)
        return before


class DeploymentPlanRepository(IdRepository[DeploymentPlan]):
    """Plans (`action` apply or destroy). Status moves are conditional updates."""

    model = DeploymentPlan

    def get_for_version(self, version_id: uuid.UUID, plan_id: uuid.UUID) -> DeploymentPlan:
        row = self._session.execute(
            self._scoped().where(
                DeploymentPlan.id == plan_id, DeploymentPlan.project_version_id == version_id
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def request(
        self,
        version_id: uuid.UUID,
        sandbox_account_id: uuid.UUID,
        action: DeploymentAction,
        variables: dict[str, Any],
    ) -> tuple[DeploymentPlan, bool]:
        """A queued plan for the version, or the one already waiting. Returns `(plan, created)`.

        Locks the version row so two requests cannot both queue a plan. A ready plan is not
        reused: asking again after a result means a fresh plan.
        """
        locked = self._session.execute(
            select(ProjectVersion.id)
            .where(
                ProjectVersion.id == version_id, ProjectVersion.partner_id == self._ctx.partner_id
            )
            .with_for_update()
        ).scalar_one_or_none()
        if locked is None:
            raise NotFound
        waiting = self._session.execute(
            self._scoped()
            .where(
                DeploymentPlan.project_version_id == version_id,
                DeploymentPlan.action == action.value,
                DeploymentPlan.status == PlanStatus.QUEUED.value,
            )
            .order_by(DeploymentPlan.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if waiting is not None:
            return waiting, False
        plan = self._add(
            project_version_id=version_id,
            sandbox_account_id=sandbox_account_id,
            action=action.value,
            variables_json=variables,
            status=PlanStatus.QUEUED.value,
            created_by=self._ctx.user_id,
        )
        return plan, True

    def list_for_version(
        self, version_id: uuid.UUID, action: DeploymentAction | None = None
    ) -> list[DeploymentPlan]:
        stmt = self._scoped().where(DeploymentPlan.project_version_id == version_id)
        if action is not None:
            stmt = stmt.where(DeploymentPlan.action == action.value)
        return list(
            self._session.execute(
                stmt.order_by(DeploymentPlan.created_at.desc(), DeploymentPlan.id.desc())
            ).scalars()
        )

    def latest(self, version_id: uuid.UUID, action: DeploymentAction) -> DeploymentPlan | None:
        plans = self.list_for_version(version_id, action)
        return plans[0] if plans else None

    def _move(self, plan_id: uuid.UUID, allowed: tuple[str, ...], **values: Any) -> bool:
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(DeploymentPlan)
                .where(
                    DeploymentPlan.id == plan_id,
                    DeploymentPlan.partner_id == self._ctx.partner_id,
                    DeploymentPlan.status.in_(allowed),
                )
                .values(**values)
            ),
        )
        return result.rowcount == 1

    def mark_ready(
        self,
        plan_id: uuid.UUID,
        *,
        plan_hash: str,
        plan_output_key: str,
        plan_json_key: str,
        plan_file_key: str,
        plan_file_sha256: str,
        state_serial: int,
        counts: dict[str, int],
        terraform_version: str,
    ) -> bool:
        """queued -> ready, writing the result once. False if the plan was not queued."""
        return self._move(
            plan_id,
            (PlanStatus.QUEUED.value,),
            status=PlanStatus.READY.value,
            plan_hash=plan_hash,
            plan_output_s3_key=plan_output_key,
            plan_json_s3_key=plan_json_key,
            plan_file_s3_key=plan_file_key,
            plan_file_sha256=plan_file_sha256,
            state_serial=state_serial,
            counts_json=counts,
            terraform_version=terraform_version,
            error=None,
        )

    def mark_failed(self, plan_id: uuid.UUID, error: str) -> bool:
        return self._move(
            plan_id, (PlanStatus.QUEUED.value,), status=PlanStatus.FAILED.value, error=error[:500]
        )

    def mark_stale(self, plan_id: uuid.UUID, observed_serial: int) -> bool:
        """ready -> stale: the sandbox state moved since the plan was made."""
        return self._move(
            plan_id,
            (PlanStatus.READY.value, PlanStatus.APPROVED.value),
            status=PlanStatus.STALE.value,
            stale_serial=observed_serial,
        )

    def mark_superseded(self, plan_id: uuid.UUID) -> bool:
        return self._move(
            plan_id,
            (PlanStatus.READY.value, PlanStatus.APPROVED.value),
            status=PlanStatus.SUPERSEDED.value,
        )

    def ready_for_account(self, sandbox_account_id: uuid.UUID) -> list[DeploymentPlan]:
        return list(
            self._session.execute(
                self._scoped().where(
                    DeploymentPlan.sandbox_account_id == sandbox_account_id,
                    DeploymentPlan.status == PlanStatus.READY.value,
                )
            ).scalars()
        )


class PlanApprovalRepository(TenantRepository[PlanApproval]):
    """Append-only. There is no update, delete or revoke here, and the database refuses them."""

    model = PlanApproval

    def for_plan(self, plan_id: uuid.UUID) -> PlanApproval | None:
        return self._session.execute(
            self._scoped().where(PlanApproval.plan_id == plan_id)
        ).scalar_one_or_none()

    def approve(self, plan: DeploymentPlan) -> PlanApproval:
        """Record the caller's approval of this plan's own hash. The approver is the caller of
        the request; the plan's hash is read from the stored plan, never from the caller."""
        if plan.plan_hash is None:
            raise ValueError("a plan with no hash cannot be approved")
        return self._add(plan_id=plan.id, plan_hash=plan.plan_hash, approved_by=self._ctx.user_id)


class DeploymentRepository(IdRepository[Deployment]):
    model = Deployment

    def for_plan(self, plan_id: uuid.UUID) -> Deployment | None:
        return self._session.execute(
            self._scoped().where(Deployment.plan_id == plan_id)
        ).scalar_one_or_none()

    def create(self, plan_id: uuid.UUID, action: DeploymentAction) -> Deployment:
        return self._add(
            plan_id=plan_id,
            action=action.value,
            status=JobStatus.QUEUED.value,
            created_by=self._ctx.user_id,
        )

    def _move(self, deployment_id: uuid.UUID, allowed: tuple[str, ...], **values: Any) -> bool:
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(Deployment)
                .where(
                    Deployment.id == deployment_id,
                    Deployment.partner_id == self._ctx.partner_id,
                    Deployment.status.in_(allowed),
                )
                .values(**values)
            ),
        )
        return result.rowcount == 1

    def mark_running(self, deployment_id: uuid.UUID) -> bool:
        return self._move(
            deployment_id,
            (JobStatus.QUEUED.value,),
            status=JobStatus.RUNNING.value,
            started_at=datetime.now(UTC),
        )

    def mark_succeeded(
        self,
        deployment_id: uuid.UUID,
        *,
        outputs: dict[str, Any],
        counts: dict[str, int],
        log_key: str | None,
        serial_after: int | None,
    ) -> bool:
        return self._move(
            deployment_id,
            (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            status=JobStatus.SUCCEEDED.value,
            finished_at=datetime.now(UTC),
            outputs_json=outputs,
            counts_json=counts,
            log_s3_key=log_key,
            serial_after=serial_after,
        )

    def mark_failed(
        self, deployment_id: uuid.UUID, *, code: str, error: str, log_key: str | None
    ) -> bool:
        return self._move(
            deployment_id,
            (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            status=JobStatus.FAILED.value,
            finished_at=datetime.now(UTC),
            error_code=code,
            error=error[:500],
            log_s3_key=log_key,
        )

    def successful_for_version(self, version_id: uuid.UUID) -> list[tuple[Deployment, str]]:
        """Succeeded deployments of the version's plans, oldest first, with their action."""
        rows = self._session.execute(
            select(Deployment)
            .join(
                DeploymentPlan,
                (DeploymentPlan.id == Deployment.plan_id)
                & (DeploymentPlan.partner_id == Deployment.partner_id),
            )
            .where(
                Deployment.partner_id == self._ctx.partner_id,
                DeploymentPlan.project_version_id == version_id,
                Deployment.status == JobStatus.SUCCEEDED.value,
            )
            .order_by(Deployment.created_at, Deployment.id)
        ).scalars()
        return [(d, d.action) for d in rows]


class LiveReportRepository(TenantRepository[LiveResourceReport]):
    """Append-only daily reports."""

    model = LiveResourceReport

    def add_report(self, report: dict[str, Any]) -> LiveResourceReport:
        return self._add(report_json=report)

    def latest(self) -> LiveResourceReport | None:
        return self._session.execute(
            self._scoped().order_by(LiveResourceReport.created_at.desc()).limit(1)
        ).scalar_one_or_none()


def _live(rows: list[Any]) -> list[dict[str, Any]]:
    """Versions whose newest successful deployment is an apply (so a later destroy ends it)."""
    newest: dict[uuid.UUID, Any] = {}
    for row in rows:  # oldest first, so later rows overwrite
        newest[row.version_id] = row
    return [
        {
            "project_id": str(r.project_id),
            "project_name": r.project_name,
            "version_id": str(r.version_id),
            "version_number": r.version_number,
            "applied_at": r.finished_at.isoformat() if r.finished_at else None,
            "resources": dict(r.counts_json or {}),
        }
        for r in newest.values()
        if r.action == DeploymentAction.APPLY.value
    ]


def live_deployments(repo: DeploymentRepository) -> list[dict[str, Any]]:
    """The partner's live sandbox deployments, from the stored deployment history. Read only."""
    rows = repo._session.execute(  # noqa: SLF001 - same module, same repository family
        select(
            Deployment.action,
            Deployment.finished_at,
            Deployment.counts_json,
            Deployment.created_at,
            DeploymentPlan.project_version_id.label("version_id"),
            ProjectVersion.project_id,
            ProjectVersion.number.label("version_number"),
            Project.name.label("project_name"),
        )
        .join(
            DeploymentPlan,
            (DeploymentPlan.id == Deployment.plan_id)
            & (DeploymentPlan.partner_id == Deployment.partner_id),
        )
        .join(
            ProjectVersion,
            (ProjectVersion.id == DeploymentPlan.project_version_id)
            & (ProjectVersion.partner_id == DeploymentPlan.partner_id),
        )
        .join(
            Project,
            (Project.id == ProjectVersion.project_id)
            & (Project.partner_id == ProjectVersion.partner_id),
        )
        .where(
            Deployment.partner_id == repo._ctx.partner_id,  # noqa: SLF001
            Deployment.status == JobStatus.SUCCEEDED.value,
        )
        .order_by(Deployment.created_at, Deployment.id)
    ).all()
    return _live(list(rows))
