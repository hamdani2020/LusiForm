"""Repositories for the foundation entities.

Immutable and append-only tables (`audit_events` here) get repositories that
subclass `IdRepository` only: reads plus `add`, no update or delete. Other tables
get repositories in the specs that use them.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.context import RequestContext
from app.data.audit_payload import sanitize
from app.data.base import IdRepository, MutableRepository, OperatorRepository, TenantRepository
from app.data.models import (
    AuditEvent,
    Deployment,
    DeploymentPlan,
    DiagramArtifact,
    IdempotencyKey,
    IntakeDraft,
    Partner,
    Project,
    ProjectVersion,
    TemplateVersion,
    User,
    UserRole,
    ValidationRun,
)
from app.enums import (
    CheckStatus,
    DeploymentAction,
    JobStatus,
    PartnerStatus,
    Role,
    RunStatus,
    TemplateStatus,
    UserStatus,
)
from app.errors import NotFound
from app.version_status import VersionFacts

# --- tenant repositories (every query is scoped to ctx.partner_id) ---


class UserRepository(MutableRepository[User]):
    model = User

    def add(
        self,
        email: str,
        *,
        display_name: str | None = None,
        cognito_sub: str | None = None,
        status: UserStatus = UserStatus.INVITED,
    ) -> User:
        return self._add(
            email=email.strip().lower(),
            display_name=display_name,
            cognito_sub=cognito_sub,
            status=status.value,
        )

    def get_by_email(self, email: str) -> User:
        stmt = self._scoped().where(User.email == email.strip().lower())
        row = self._session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def set_status(self, id: uuid.UUID, status: UserStatus) -> User:  # noqa: A002
        return self._update(id, status=status.value)

    def set_display_name(self, id: uuid.UUID, display_name: str | None) -> User:  # noqa: A002
        return self._update(id, display_name=display_name)


class UserRoleRepository(TenantRepository[UserRole]):
    model = UserRole

    def roles_for(self, user_id: uuid.UUID) -> frozenset[Role]:
        stmt = self._scoped().where(UserRole.user_id == user_id)
        return frozenset(Role(r.role) for r in self._session.execute(stmt).scalars())

    def grant(self, user_id: uuid.UUID, role: Role) -> UserRole:
        owned = self._session.execute(
            select(User.id).where(User.id == user_id, User.partner_id == self._ctx.partner_id)
        ).scalar_one_or_none()
        if owned is None:
            raise NotFound  # another partner's user looks exactly like a missing one
        return self._add(user_id=user_id, role=role.value)

    def revoke(self, user_id: uuid.UUID, role: Role) -> None:
        stmt = delete(UserRole).where(
            UserRole.user_id == user_id,
            UserRole.role == role.value,
            UserRole.partner_id == self._ctx.partner_id,
        )
        result: CursorResult[Any] = self._session.execute(stmt)  # type: ignore[assignment]
        if result.rowcount == 0:
            raise NotFound


@dataclass(frozen=True, slots=True)
class ProjectSummary:
    """A project and its highest version number (None when no version exists yet)."""

    project: Project
    current_version: int | None


class ProjectRepository(MutableRepository[Project]):
    model = Project

    def add(self, name: str, *, customer_name: str = "", region: str = "us-east-1") -> Project:
        # Defaults keep foundation callers working; the projects API (later task) always
        # passes both and validates the region against the supported list.
        return self._add(
            name=name,
            customer_name=customer_name,
            region=region,
            created_by=self._ctx.user_id,
        )

    def rename(self, id: uuid.UUID, name: str) -> Project:  # noqa: A002
        return self._update(id, name=name)

    def _summary_query(self) -> Select[Any]:
        """Projects of the caller's partner with the highest version number (or NULL).

        Both the projects and the version subquery are filtered by `partner_id`.
        """
        latest = (
            select(ProjectVersion.project_id, func.max(ProjectVersion.number).label("number"))
            .where(ProjectVersion.partner_id == self._ctx.partner_id)
            .group_by(ProjectVersion.project_id)
            .subquery()
        )
        return (
            self._scoped()
            .add_columns(latest.c.number)
            .outerjoin(latest, latest.c.project_id == Project.id)
        )

    def list_summaries(self, *, created_by: uuid.UUID | None = None) -> list[ProjectSummary]:
        """The partner's projects, newest activity first. `created_by` narrows to one owner."""
        stmt = self._summary_query()
        if created_by is not None:
            stmt = stmt.where(Project.created_by == created_by)
        stmt = stmt.order_by(Project.updated_at.desc(), Project.id)
        return [ProjectSummary(p, n) for p, n in self._session.execute(stmt).all()]

    def get_summary(self, id: uuid.UUID) -> ProjectSummary:  # noqa: A002
        row = self._session.execute(self._summary_query().where(Project.id == id)).one_or_none()
        if row is None:
            raise NotFound
        return ProjectSummary(row[0], row[1])


class IntakeDraftRepository(MutableRepository[IntakeDraft]):
    model = IntakeDraft

    def get_for_project(self, project_id: uuid.UUID) -> IntakeDraft:
        stmt = self._scoped().where(IntakeDraft.project_id == project_id)
        row = self._session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def _require_project(self, project_id: uuid.UUID) -> None:
        owned = self._session.execute(
            select(Project.id).where(
                Project.id == project_id, Project.partner_id == self._ctx.partner_id
            )
        ).scalar_one_or_none()
        if owned is None:
            raise NotFound  # another partner's project looks exactly like a missing one

    def save(
        self,
        project_id: uuid.UUID,
        intake_json: dict[str, Any],
        *,
        dismissed_suggestions: list[str] | None = None,
    ) -> IntakeDraft:
        """Create or replace the draft for a project owned by the caller's partner.

        Records the caller as `updated_by`. `dismissed_suggestions=None` leaves the stored
        list unchanged (empty for a new draft).
        """
        self._require_project(project_id)
        try:
            existing = self.get_for_project(project_id)
        except NotFound:
            return self._add(
                project_id=project_id,
                intake_json=intake_json,
                updated_by=self._ctx.user_id,
                dismissed_suggestions=dismissed_suggestions or [],
            )
        values: dict[str, Any] = {"intake_json": intake_json, "updated_by": self._ctx.user_id}
        if dismissed_suggestions is not None:
            values["dismissed_suggestions"] = dismissed_suggestions
        return self._update(existing.id, **values)

    def merge(
        self,
        project_id: uuid.UUID,
        fields: dict[str, Any],
        *,
        dismissed_suggestions: list[str] | None = None,
    ) -> IntakeDraft:
        """Overlay `fields` on the stored draft (creating it if needed) and save.

        The existing row is locked (`FOR UPDATE`) so two concurrent partial saves do not
        lose each other's fields.
        """
        self._require_project(project_id)
        locked = self._session.execute(
            self._scoped().where(IntakeDraft.project_id == project_id).with_for_update()
        ).scalar_one_or_none()
        current = dict(locked.intake_json) if locked is not None else {}
        return self.save(
            project_id, {**current, **fields}, dismissed_suggestions=dismissed_suggestions
        )


class ProjectVersionRepository(IdRepository[ProjectVersion]):
    """Insert only: project versions are immutable (the database rejects update and delete).

    Subclasses `IdRepository`, so there is no update or delete method. Edits create a new row.
    """

    model = ProjectVersion

    def list_for_project(
        self, project_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> list[ProjectVersion]:
        """The project's versions, newest first. Scoped to the caller's partner."""
        stmt = (
            self._scoped()
            .where(ProjectVersion.project_id == project_id)
            .order_by(ProjectVersion.number.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self._session.execute(stmt).scalars())

    def get_for_project(self, project_id: uuid.UUID, id: uuid.UUID) -> ProjectVersion:  # noqa: A002
        """One version of the given project; another project's or partner's version is NotFound."""
        row = self._session.execute(
            self._scoped().where(ProjectVersion.project_id == project_id, ProjectVersion.id == id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def _lock_project(self, project_id: uuid.UUID) -> None:
        """Lock the project row (`FOR UPDATE`) so numbering is serialized per project."""
        locked = self._session.execute(
            select(Project.id)
            .where(Project.id == project_id, Project.partner_id == self._ctx.partner_id)
            .with_for_update()
        ).scalar_one_or_none()
        if locked is None:
            raise NotFound  # another partner's project looks exactly like a missing one

    def create(
        self,
        project_id: uuid.UUID,
        *,
        template_version_id: uuid.UUID,
        intake_json: dict[str, Any],
        parameters_json: dict[str, Any],
        source_version_id: uuid.UUID | None = None,
    ) -> ProjectVersion:
        """Insert the next version of a project owned by the caller's partner.

        Locks the project row, reads `max(number)` and inserts `max + 1`. The unique
        constraint on `(project_id, number)` is a second guard: a conflict retries once.
        """
        for attempt in (1, 2):
            self._lock_project(project_id)
            highest = self._session.execute(
                select(func.max(ProjectVersion.number)).where(
                    ProjectVersion.project_id == project_id,
                    ProjectVersion.partner_id == self._ctx.partner_id,
                )
            ).scalar_one()
            try:
                with self._session.begin_nested():
                    row = self._add(
                        project_id=project_id,
                        number=(highest or 0) + 1,
                        template_version_id=template_version_id,
                        intake_json=intake_json,
                        parameters_json=parameters_json,
                        source_version_id=source_version_id,
                        created_by=self._ctx.user_id,
                    )
            except IntegrityError:
                if attempt == 2:
                    raise
                continue
            self._session.execute(
                update(Project)
                .where(Project.id == project_id, Project.partner_id == self._ctx.partner_id)
                .values(updated_at=func.now())
            )
            return row
        raise AssertionError("unreachable")  # pragma: no cover


def _semver_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class TemplateCatalogRepository:
    """Read-only view of `template_versions` for tenant routes.

    `template_versions` is platform-global (no `partner_id`) and immutable, so every partner
    may read it. This class has no write method; operators publish through
    `TemplateVersionRepository`.
    """

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self._ctx = ctx
        self._session = session

    def get(self, id: uuid.UUID) -> TemplateVersion:  # noqa: A002
        row = self._session.get(TemplateVersion, id)
        if row is None:
            raise NotFound
        return row

    def newest(
        self, template_id: str, statuses: Collection[TemplateStatus]
    ) -> TemplateVersion | None:
        """The highest semver version of a template whose status is in `statuses`."""
        stmt = select(TemplateVersion).where(
            TemplateVersion.template_id == template_id,
            TemplateVersion.status.in_([s.value for s in statuses]),
        )
        rows = list(self._session.execute(stmt).scalars())
        return max(rows, key=lambda r: _semver_key(r.version), default=None)


class StatusFactsRepository:
    """Read-only: the stored facts `version_status` derives status from.

    Joins validation runs, diagram artifacts and deployments, all filtered by the caller's
    partner. One call per table for a whole project or for every project of the partner.
    """

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self._ctx = ctx
        self._session = session

    def parity_passed(self, version_id: uuid.UUID) -> bool:
        """Whether the version's newest diagram result passed both of its checks."""
        row = self._session.execute(
            select(DiagramArtifact.validation_status, DiagramArtifact.parity_status)
            .where(
                DiagramArtifact.partner_id == self._ctx.partner_id,
                DiagramArtifact.project_version_id == version_id,
            )
            .order_by(DiagramArtifact.created_at.desc(), DiagramArtifact.id.desc())
            .limit(1)
        ).first()
        return row is not None and row[0] == row[1] == CheckStatus.PASSED.value

    def for_project(self, project_id: uuid.UUID) -> list[VersionFacts]:
        return self._load(project_id).get(project_id, [])

    def for_partner(self) -> dict[uuid.UUID, list[VersionFacts]]:
        """Facts of every version, grouped by project id."""
        return self._load(None)

    def _load(self, project_id: uuid.UUID | None) -> dict[uuid.UUID, list[VersionFacts]]:
        pid = self._ctx.partner_id
        versions_stmt = select(
            ProjectVersion.id,
            ProjectVersion.project_id,
            ProjectVersion.number,
            ProjectVersion.parameters_json,
        ).where(ProjectVersion.partner_id == pid)
        if project_id is not None:
            versions_stmt = versions_stmt.where(ProjectVersion.project_id == project_id)
        versions = self._session.execute(versions_stmt).all()
        ids = [v.id for v in versions]
        if not ids:
            return {}

        # A tool passed when its run in the version's latest validation job has status `passed`
        # and counts no blocking finding. `exit_code` is not used: Checkov exits 1 for low-
        # severity findings that do not block. An errored run (timeout, crash) never passes.
        runs = self._session.execute(
            select(
                ValidationRun.project_version_id,
                ValidationRun.validation_job_id,
                ValidationRun.tool,
                ValidationRun.status,
                ValidationRun.severity_counts_json,
            )
            .where(
                ValidationRun.partner_id == pid,
                ValidationRun.project_version_id.in_(ids),
                ValidationRun.validation_job_id.is_not(None),
            )
            .order_by(ValidationRun.created_at, ValidationRun.id)
        ).all()
        latest_job: dict[uuid.UUID, uuid.UUID] = {}
        for version_id, job_id, *_ in runs:
            latest_job[version_id] = job_id  # later rows overwrite earlier ones
        passed: dict[uuid.UUID, set[str]] = {}
        for version_id, job_id, tool, status, counts in runs:
            if job_id != latest_job[version_id]:
                continue
            if status == RunStatus.PASSED.value and int(counts.get("HIGH", 0)) == 0:
                passed.setdefault(version_id, set()).add(tool)

        # The newest diagram result of each version decides parity.
        diagrams = self._session.execute(
            select(
                DiagramArtifact.project_version_id,
                DiagramArtifact.validation_status,
                DiagramArtifact.parity_status,
            )
            .where(
                DiagramArtifact.partner_id == pid,
                DiagramArtifact.project_version_id.in_(ids),
            )
            .order_by(DiagramArtifact.created_at, DiagramArtifact.id)
        ).all()
        newest: dict[uuid.UUID, tuple[str, str]] = {}
        for version_id, validation_status, parity_status in diagrams:
            newest[version_id] = (validation_status, parity_status)  # later rows overwrite
        parity = {
            v for v, statuses in newest.items() if statuses == (CheckStatus.PASSED.value,) * 2
        }

        # The latest succeeded deployment per version: applied unless a destroy came after.
        deployments = self._session.execute(
            select(DeploymentPlan.project_version_id, Deployment.action)
            .join(
                DeploymentPlan,
                (DeploymentPlan.id == Deployment.plan_id)
                & (DeploymentPlan.partner_id == Deployment.partner_id),
            )
            .where(
                Deployment.partner_id == pid,
                DeploymentPlan.project_version_id.in_(ids),
                Deployment.status == JobStatus.SUCCEEDED.value,
            )
            .order_by(Deployment.created_at, Deployment.id)
        ).all()
        last_action: dict[uuid.UUID, str] = {}
        for version_id, action in deployments:
            last_action[version_id] = action
        applied = {v for v, a in last_action.items() if a == DeploymentAction.APPLY.value}

        out: dict[uuid.UUID, list[VersionFacts]] = {}
        for v in versions:
            out.setdefault(v.project_id, []).append(
                VersionFacts(
                    number=v.number,
                    parameters=v.parameters_json,
                    tools_passed=frozenset(passed.get(v.id, ())),
                    parity_passed=v.id in parity,
                    sandbox_applied=v.id in applied,
                )
            )
        return out


class AuditEventRepository(IdRepository[AuditEvent]):
    """Insert only. No update or delete method exists, and the database rejects both."""

    model = AuditEvent

    def add(
        self,
        action: str,
        target_type: str,
        *,
        target_id: uuid.UUID | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
    ) -> AuditEvent:
        return self._add(
            actor_user_id=None if self._ctx.system else self._ctx.user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before_json=sanitize(before),
            after_json=sanitize(after),
        )


class IdempotencyKeyRepository(IdRepository[IdempotencyKey]):
    """Replay store for writes. Rows are never updated; they are inserted and later purged.

    Subclasses `IdRepository` (not `MutableRepository`), so there is no generic update or
    delete; the only removal is the TTL purge below, scoped to the caller's partner.
    """

    model = IdempotencyKey

    DEFAULT_TTL = timedelta(hours=24)

    def find(self, key: str, route: str, *, now: datetime | None = None) -> IdempotencyKey | None:
        """The live (unexpired) record for this key and route, or None."""
        stmt = self._scoped().where(
            IdempotencyKey.key == key,
            IdempotencyKey.route == route,
            IdempotencyKey.expires_at > (now or datetime.now(UTC)),
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def store(
        self,
        key: str,
        route: str,
        request_hash: str,
        response_status: int,
        response_json: dict[str, Any],
        *,
        ttl: timedelta | None = None,
        now: datetime | None = None,
    ) -> IdempotencyKey:
        """Record the response for a key. An expired record for the same key is replaced.

        A live record for the same key raises `IntegrityError` (unique constraint); callers
        `find` first and treat a concurrent loser as a replay.
        """
        current = now or datetime.now(UTC)
        self._session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.partner_id == self._ctx.partner_id,
                IdempotencyKey.key == key,
                IdempotencyKey.route == route,
                IdempotencyKey.expires_at <= current,
            )
        )
        return self._add(
            key=key,
            route=route,
            request_hash=request_hash,
            response_status=response_status,
            response_json=response_json,
            expires_at=current + (ttl or self.DEFAULT_TTL),
        )

    def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete this partner's expired records. Returns how many were removed."""
        stmt = delete(IdempotencyKey).where(
            IdempotencyKey.partner_id == self._ctx.partner_id,
            IdempotencyKey.expires_at <= (now or datetime.now(UTC)),
        )
        result = cast("CursorResult[Any]", self._session.execute(stmt))
        return result.rowcount


class CurrentPartnerRepository:
    """Read-only view of the caller's *own* partner row (e.g. its name for the app shell).

    `partners` is the tenant root and has no `partner_id` column, so this is not a
    `TenantRepository`; the scoping is `partners.id = ctx.partner_id`, fixed by the context.
    There is no way to ask for another partner.
    """

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self._ctx = ctx
        self._session = session

    def get(self) -> Partner:
        row = self._session.execute(
            select(Partner).where(Partner.id == self._ctx.partner_id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row


# --- operator repositories (non-tenant tables; platform_operator only) ---


class PartnerRepository(OperatorRepository):
    def add(self, name: str) -> Partner:
        row = Partner(name=name)
        self._session.add(row)
        self._session.flush()
        return row

    def get(self, id: uuid.UUID) -> Partner:  # noqa: A002
        row = self._session.get(Partner, id)
        if row is None:
            raise NotFound
        return row

    def list_all(self, *, limit: int = 100, offset: int = 0) -> list[Partner]:
        stmt = select(Partner).order_by(Partner.name, Partner.id).limit(limit).offset(offset)
        return list(self._session.execute(stmt).scalars())

    def set_status(self, id: uuid.UUID, status: PartnerStatus) -> Partner:  # noqa: A002
        row = self.get(id)
        row.status = status.value
        self._session.flush()
        return row


class IdempotencyCleanupRepository(OperatorRepository):
    """Cross-partner TTL cleanup of expired idempotency records (maintenance job)."""

    def purge_expired(self, *, now: datetime | None = None) -> int:
        stmt = delete(IdempotencyKey).where(IdempotencyKey.expires_at <= (now or datetime.now(UTC)))
        result = cast("CursorResult[Any]", self._session.execute(stmt))
        return result.rowcount


class TemplateVersionRepository(OperatorRepository):
    """`template_versions` is platform-global and immutable except its forward status move."""

    def add(self, template_id: str, version: str, schema_json: dict[str, Any]) -> TemplateVersion:
        row = TemplateVersion(template_id=template_id, version=version, schema_json=schema_json)
        self._session.add(row)
        self._session.flush()
        return row

    def get(self, id: uuid.UUID) -> TemplateVersion:  # noqa: A002
        row = self._session.get(TemplateVersion, id)
        if row is None:
            raise NotFound
        return row

    def list_all(self, *, limit: int = 100, offset: int = 0) -> list[TemplateVersion]:
        stmt = (
            select(TemplateVersion)
            .order_by(TemplateVersion.template_id, TemplateVersion.version)
            .limit(limit)
            .offset(offset)
        )
        return list(self._session.execute(stmt).scalars())

    def set_status(self, id: uuid.UUID, status: TemplateStatus) -> TemplateVersion:  # noqa: A002
        row = self.get(id)
        row.status = status.value
        self._session.flush()
        return row


class OperatorAuditRepository(OperatorRepository):
    """Insert-only audit for cross-partner operator access.

    Defaults to the operator's own partner. A route that reads one specific partner's
    data passes that partner's id so the event is attributable to the data owner.
    """

    def add(
        self,
        action: str,
        target_type: str,
        *,
        partner_id: uuid.UUID | None = None,
        target_id: uuid.UUID | None = None,
        after: dict[str, Any] | None = None,
    ) -> AuditEvent:
        row = AuditEvent(
            partner_id=partner_id or self._ctx.partner_id,
            actor_user_id=None if self._ctx.system else self._ctx.user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            after_json=sanitize(after),
        )
        self._session.add(row)
        self._session.flush()
        return row
