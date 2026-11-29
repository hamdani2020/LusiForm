"""The result consumer: applies the worker's results to the tenant database.

The worker has no database access, so it reports on the results queue and only the API writes.
For each message the consumer:

1. parses it against the shared contract (`lusiform_common.messages`);
2. finds the job by id and takes the **partner, version and project from the database**, never
   from the message, then works under that partner's tenant context;
3. applies the result through the repository layer, inside one transaction.

Results are idempotent by job id. Every transition is a conditional update (`queued -> running`,
`queued or running -> succeeded or failed`), so a redelivered, late or duplicated message
changes nothing and writes no second set of rows or audit entries.

A succeeded result is checked before anything is recorded: the object keys must sit under this
job's own `<partner>/<project>/v<number>/` prefix. A result that names anything else is refused
and the job is failed with a safe message, so a bad message cannot point the API at another
partner's artifacts.

Messages that cannot be applied (invalid JSON, an unknown job id) are left on the queue, where
the queue's redrive policy moves them to the dead-letter queue for inspection.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common import get_logger
from lusiform_common.messages import (
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    artifact_prefix,
    parse_result,
)
from pydantic import ValidationError

from app import metrics
from app.audit import record
from app.data.database import Database, TenantRepositories
from app.data.generation import GraphConflict
from app.hooks import on_generation_succeeded

log = get_logger("api.results")

KIND_MANIFEST = "manifest"
KIND_TERRAFORM = "terraform"

UNEXPECTED_RESULT = "Generation produced an unexpected result. Please try again."


class Applied(StrEnum):
    APPLIED = "applied"  # the job changed
    DUPLICATE = "duplicate"  # already applied or the job already finished: nothing changed
    UNKNOWN_JOB = "unknown_job"  # no such job: do not delete the message


class QueueReceiver(Protocol):
    def receive_message(self, **kwargs: Any) -> Any: ...
    def delete_message(self, **kwargs: Any) -> Any: ...


@dataclass(slots=True)
class _Context:
    repos: TenantRepositories
    partner_id: uuid.UUID  # from the database, never from the message
    job_id: uuid.UUID
    version: Any  # repository ProjectVersion row
    created_at: datetime  # when the job was requested
    # Set when this result finished the job; metrics are emitted only after the commit.
    finished_as: str | None = field(default=None)


def apply_result(
    db: Database,
    result: GenerationStarted | GenerationSucceeded | GenerationFailed,
    *,
    on_succeeded: Callable[[TenantRepositories, Any], None] = on_generation_succeeded,
) -> Applied:
    with db.system() as system:
        owner = system.jobs.owner_of(result.job_id)
    if owner is None:
        return Applied.UNKNOWN_JOB

    with db.system_tenant(owner.partner_id) as repos:
        job = repos.generation_jobs.get(result.job_id)
        version = repos.project_versions.get(job.project_version_id)
        ctx = _Context(repos, owner.partner_id, job.id, version, job.created_at)
        if isinstance(result, GenerationStarted):
            applied = _started(ctx)
        elif isinstance(result, GenerationSucceeded):
            applied = _succeeded(ctx, result, on_succeeded)
        else:
            applied = _failed(ctx, result.message, code=result.code)

    if ctx.finished_as is not None:  # committed: count it once
        metrics.emit("GenerationJobs", dimensions={"Outcome": ctx.finished_as})
        metrics.emit(
            "GenerationJobDuration",
            (datetime.now(UTC) - ctx.created_at).total_seconds() * 1000,
            unit="Milliseconds",
            dimensions={"Outcome": ctx.finished_as},
        )
    return applied


def _audit(ctx: _Context, action: str, **after: Any) -> None:
    record(
        ctx.repos,
        action,
        "generation_job",
        target_id=ctx.job_id,
        after={"version_id": str(ctx.version.id), "version_number": ctx.version.number, **after},
    )


def _started(ctx: _Context) -> Applied:
    if not ctx.repos.generation_jobs.mark_running(ctx.job_id):
        return Applied.DUPLICATE
    _audit(ctx, "generation.started")
    return Applied.APPLIED


def _failed(ctx: _Context, message: str, *, code: str) -> Applied:
    if not ctx.repos.generation_jobs.mark_failed(ctx.job_id, message):
        return Applied.DUPLICATE
    _audit(ctx, "generation.failed", code=code)
    ctx.finished_as = "failed"
    return Applied.APPLIED


def _succeeded(
    ctx: _Context,
    result: GenerationSucceeded,
    on_succeeded: Callable[[TenantRepositories, Any], None],
) -> Applied:
    repos, version = ctx.repos, ctx.version
    prefix = artifact_prefix(ctx.partner_id, version.project_id, version.number)
    expected = {
        "graph": f"{prefix}graph.json",
        "manifest": f"{prefix}manifest.json",
        "terraform": f"{prefix}terraform/",
    }
    got = {
        "graph": result.graph.key,
        "manifest": result.manifest.key,
        "terraform": result.terraform.key,
    }
    if got != expected:
        log.error("result names objects outside the job's prefix", job_id=str(ctx.job_id))
        return _failed(ctx, UNEXPECTED_RESULT, code="invalid_result")

    if not repos.generation_jobs.mark_succeeded(ctx.job_id):
        return Applied.DUPLICATE
    try:
        repos.architecture_graphs.record(version.id, result.graph.key, result.graph.sha256)
    except GraphConflict:
        # Same inputs must give the same graph. Roll this transaction back and fail the job.
        raise _Conflict from None
    repos.artifacts.add_artifact(
        version.id, KIND_MANIFEST, result.manifest.key, result.manifest.sha256
    )
    repos.artifacts.add_artifact(
        version.id, KIND_TERRAFORM, result.terraform.key, result.terraform.sha256
    )
    _audit(ctx, "generation.succeeded", files=result.file_count)
    on_succeeded(repos, version)
    ctx.finished_as = "succeeded"
    return Applied.APPLIED


class _Conflict(Exception):  # noqa: N818 - internal control flow
    pass


class ResultConsumer:
    def __init__(
        self,
        db: Database,
        sqs: QueueReceiver,
        queue_url: str,
        *,
        wait_seconds: int = 10,
        batch_size: int = 10,
    ) -> None:
        self._db = db
        self._sqs = sqs
        self._queue_url = queue_url
        self._wait = wait_seconds
        self._batch = batch_size

    def poll_once(self) -> int:
        """Receive and apply one batch. Returns the number of messages received."""
        try:
            response = self._sqs.receive_message(
                QueueUrl=self._queue_url,
                MaxNumberOfMessages=self._batch,
                WaitTimeSeconds=self._wait,
            )
        except (BotoCoreError, ClientError) as exc:
            log.error("result queue error", error=type(exc).__name__)
            return 0
        messages = response.get("Messages", [])
        for message in messages:
            if self._handle(message):
                self._sqs.delete_message(
                    QueueUrl=self._queue_url, ReceiptHandle=message["ReceiptHandle"]
                )
        return len(messages)

    def _handle(self, message: dict[str, Any]) -> bool:
        """True when the message is finished with and may be deleted."""
        try:
            result = parse_result(str(message.get("Body", "")))
        except ValidationError:
            log.warning("invalid result message left on queue", message_id=message.get("MessageId"))
            return False
        try:
            outcome = apply_result(self._db, result)
        except _Conflict:
            # The success was rolled back. Record the failure in a fresh transaction.
            outcome = self._fail_after_conflict(result.job_id)
        except Exception as exc:  # noqa: BLE001 - a database error: retry on redelivery
            log.error(
                "could not apply result; will be redelivered",
                job_id=str(result.job_id),
                error=type(exc).__name__,
            )
            return False
        if outcome is Applied.UNKNOWN_JOB:
            log.warning("result for an unknown job left on queue", job_id=str(result.job_id))
            return False
        log.info("result applied", job_id=str(result.job_id), type=result.type, outcome=outcome)
        return True

    def _fail_after_conflict(self, job_id: uuid.UUID) -> Applied:
        failed = GenerationFailed(job_id=job_id, code="graph_conflict", message=UNEXPECTED_RESULT)
        return apply_result(self._db, failed)
