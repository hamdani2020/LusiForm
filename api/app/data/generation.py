"""Repositories for the generation pipeline: jobs, the outbox, graphs and artifacts.

Tenant repositories (`GenerationJobRepository`, `OutboxRepository`, `ArchitectureGraphRepository`,
`ArtifactRepository`) apply `partner_id` from the context like every other repository.

`OutboxPublisherRepository` and `JobDirectoryRepository` are the two deliberate exceptions.
They serve background components with no user (the outbox publisher and the result consumer)
and are reachable only through `Database.system()`, which no route uses (a test enforces it).
They expose the least that work needs: which messages are waiting, and which partner owns a
job. The result consumer then switches to an ordinary tenant context for that partner, taken
from the database row and never from the queue message.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.data.base import IdRepository, TenantRepository
from app.data.models import (
    ArchitectureGraph,
    Artifact,
    Deployment,
    DeploymentPlan,
    GenerationJob,
    OutboxMessage,
    Project,
    ProjectVersion,
    SandboxAccount,
)
from app.enums import JobKind, JobStatus
from app.errors import NotFound

REUSABLE_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.SUCCEEDED.value)


class GraphConflict(Exception):  # noqa: N818 - domain name
    """A version already has a different stored graph. Graphs are immutable."""


class GenerationJobRepository(IdRepository[GenerationJob]):
    """One row per generation attempt. A failed attempt is never reused: a new row is made.

    Not a `MutableRepository`: there is no generic update and no delete. A job's status only
    moves forward through the `mark_*` methods.
    """

    model = GenerationJob

    def get_for_version(self, version_id: uuid.UUID, job_id: uuid.UUID) -> GenerationJob:
        row = self._session.execute(
            self._scoped().where(
                GenerationJob.id == job_id, GenerationJob.project_version_id == version_id
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def latest_for_version(
        self, version_id: uuid.UUID, kind: JobKind = JobKind.GENERATE
    ) -> GenerationJob | None:
        stmt = (
            self._scoped()
            .where(GenerationJob.project_version_id == version_id, GenerationJob.kind == kind.value)
            .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def create(self, version_id: uuid.UUID, kind: JobKind = JobKind.GENERATE) -> GenerationJob:
        return self._add(
            project_version_id=version_id, kind=kind.value, status=JobStatus.QUEUED.value
        )

    def get_or_create(
        self, version_id: uuid.UUID, kind: JobKind = JobKind.GENERATE
    ) -> tuple[GenerationJob, bool]:
        """The version's queued, running or succeeded job of this kind, or a new one after a
        failure.

        Locks the project row so two concurrent requests cannot both start a job.
        Returns `(job, created)`. The caller adds the outbox message when `created`.
        """
        version = self._session.execute(
            select(ProjectVersion).where(
                ProjectVersion.id == version_id,
                ProjectVersion.partner_id == self._ctx.partner_id,
            )
        ).scalar_one_or_none()
        if version is None:
            raise NotFound
        locked = self._session.execute(
            select(Project.id)
            .where(Project.id == version.project_id, Project.partner_id == self._ctx.partner_id)
            .with_for_update()
        ).scalar_one_or_none()
        if locked is None:
            raise NotFound
        existing = self._session.execute(
            self._scoped()
            .where(
                GenerationJob.project_version_id == version_id,
                GenerationJob.kind == kind.value,
                GenerationJob.status.in_(REUSABLE_STATUSES),
            )
            .order_by(GenerationJob.created_at.desc(), GenerationJob.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False
        return self.create(version_id, kind), True

    # -- transitions: each is a conditional update, so a repeated message changes nothing --

    def _transition(self, job_id: uuid.UUID, allowed: tuple[str, ...], **values: Any) -> bool:
        stmt = (
            update(GenerationJob)
            .where(
                GenerationJob.id == job_id,
                GenerationJob.partner_id == self._ctx.partner_id,
                GenerationJob.status.in_(allowed),
            )
            .values(**values)
        )
        result = cast("CursorResult[Any]", self._session.execute(stmt))
        return result.rowcount == 1

    def mark_running(self, job_id: uuid.UUID, *, now: datetime | None = None) -> bool:
        """queued -> running. False if the job is already past `queued`."""
        return self._transition(
            job_id,
            (JobStatus.QUEUED.value,),
            status=JobStatus.RUNNING.value,
            started_at=now or datetime.now(UTC),
        )

    def mark_succeeded(self, job_id: uuid.UUID, *, now: datetime | None = None) -> bool:
        """queued or running -> succeeded. False if the job already finished."""
        return self._transition(
            job_id,
            (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            status=JobStatus.SUCCEEDED.value,
            finished_at=now or datetime.now(UTC),
            error=None,
        )

    def mark_failed(self, job_id: uuid.UUID, error: str, *, now: datetime | None = None) -> bool:
        """queued or running -> failed, with a message safe to show. False if already finished."""
        return self._transition(
            job_id,
            (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            status=JobStatus.FAILED.value,
            finished_at=now or datetime.now(UTC),
            error=error,
        )


class OutboxRepository(TenantRepository[OutboxMessage]):
    """Adds messages in the caller's transaction. Publishing is the publisher's job."""

    model = OutboxMessage

    def add_message(self, queue: str, payload: dict[str, Any]) -> OutboxMessage:
        return self._add(queue=queue, payload_json=payload)


class ArchitectureGraphRepository(IdRepository[ArchitectureGraph]):
    """Insert only: a stored graph is immutable, one per version."""

    model = ArchitectureGraph

    def for_version(self, version_id: uuid.UUID) -> ArchitectureGraph:
        row = self._session.execute(
            self._scoped().where(ArchitectureGraph.project_version_id == version_id)
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def record(self, version_id: uuid.UUID, key: str, sha256: str) -> bool:
        """Store the graph reference. False if the same graph is already stored.

        Raises `GraphConflict` if the version has a different graph: the same inputs must give
        the same bytes, so a second hash means something is wrong.
        """
        existing = self._session.execute(
            self._scoped().where(ArchitectureGraph.project_version_id == version_id)
        ).scalar_one_or_none()
        if existing is not None:
            if existing.sha256 == sha256:
                return False
            raise GraphConflict
        self._add(project_version_id=version_id, graph_json_s3_key=key, sha256=sha256)
        return True


class ArtifactRepository(IdRepository[Artifact]):
    """Insert only: artifacts are append-only."""

    model = Artifact

    def add_artifact(self, version_id: uuid.UUID, kind: str, key: str, sha256: str) -> Artifact:
        return self._add(project_version_id=version_id, kind=kind, s3_key=key, sha256=sha256)

    def list_for_version(self, version_id: uuid.UUID, kind: str | None = None) -> list[Artifact]:
        stmt = self._scoped().where(Artifact.project_version_id == version_id)
        if kind is not None:
            stmt = stmt.where(Artifact.kind == kind)
        stmt = stmt.order_by(Artifact.created_at, Artifact.id)
        return list(self._session.execute(stmt).scalars())


# --- system-level access for background components (no user, no route) ---


@dataclass(frozen=True, slots=True)
class PendingMessage:
    id: uuid.UUID
    queue: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class JobOwner:
    """Who owns a job, from the database. Never taken from a queue message."""

    partner_id: uuid.UUID
    version_id: uuid.UUID
    kind: str  # generate, validate, package, diagram, plan, apply or verify


class OutboxPublisherRepository:
    """Unpublished outbox messages across partners, for the publisher only."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, limit: int) -> list[PendingMessage]:
        """The oldest unpublished messages, locked so two publishers never take the same ones."""
        rows = self._session.execute(
            select(OutboxMessage)
            .where(OutboxMessage.published_at.is_(None))
            .order_by(OutboxMessage.created_at, OutboxMessage.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).scalars()
        return [PendingMessage(r.id, r.queue, dict(r.payload_json)) for r in rows]

    def mark_published(self, message_id: uuid.UUID, *, now: datetime | None = None) -> None:
        self._session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.id == message_id)
            .values(published_at=now or datetime.now(UTC), last_error=None)
        )

    def mark_failed(self, message_id: uuid.UUID, reason: str) -> None:
        """Count the failed attempt and keep a short reason (an error class, never a payload)."""
        self._session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.id == message_id)
            .values(attempts=OutboxMessage.attempts + 1, last_error=reason[:200])
        )


class JobDirectoryRepository:
    """Finds the partner and version that own a generation job."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def partners_with_verified_sandbox(self) -> list[uuid.UUID]:
        """Partners whose sandbox account is verified (the daily report's scope)."""
        rows = self._session.execute(
            select(SandboxAccount.partner_id).where(SandboxAccount.status == "verified")
        ).scalars()
        return list(rows)

    def owner_of(self, job_id: uuid.UUID) -> JobOwner | None:
        row = self._session.execute(
            select(
                GenerationJob.partner_id, GenerationJob.project_version_id, GenerationJob.kind
            ).where(GenerationJob.id == job_id)
        ).one_or_none()
        if row is not None:
            return JobOwner(row[0], row[1], row[2])
        # Sandbox work has no generation_jobs row: a plan, a deployment (apply or destroy run)
        # and a sandbox verification are each identified by their own table's id.
        plan = self._session.execute(
            select(DeploymentPlan.partner_id, DeploymentPlan.project_version_id).where(
                DeploymentPlan.id == job_id
            )
        ).one_or_none()
        if plan is not None:
            return JobOwner(plan[0], plan[1], "plan")
        run = self._session.execute(
            select(Deployment.partner_id, DeploymentPlan.project_version_id)
            .join(
                DeploymentPlan,
                (DeploymentPlan.id == Deployment.plan_id)
                & (DeploymentPlan.partner_id == Deployment.partner_id),
            )
            .where(Deployment.id == job_id)
        ).one_or_none()
        if run is not None:
            return JobOwner(run[0], run[1], "apply")
        account = self._session.execute(
            select(SandboxAccount.partner_id, SandboxAccount.id).where(SandboxAccount.id == job_id)
        ).one_or_none()
        if account is not None:
            return JobOwner(account[0], account[1], "verify")
        return None


class SystemRepositories:
    """Background-only repositories. Obtained from `Database.system()`."""

    def __init__(self, session: Session) -> None:
        self.outbox = OutboxPublisherRepository(session)
        self.jobs = JobDirectoryRepository(session)
