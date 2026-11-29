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

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common import get_logger
from lusiform_common.messages import (
    DiagramFailed,
    DiagramStarted,
    DiagramSucceeded,
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    PackageFailed,
    PackageStarted,
    PackageSucceeded,
    Result,
    ValidationFailed,
    ValidationFinished,
    ValidationStarted,
    artifact_prefix,
    base_package_key,
    diagram_keys,
    parse_result,
)
from lusiform_common.validation import ValidationReport, terraform_gate
from pydantic import ValidationError

from app import metrics, pipeline
from app.artifacts import ArtifactReader, ArtifactUnavailable
from app.audit import record
from app.data.database import Database, TenantRepositories
from app.data.generation import GraphConflict
from app.enums import JobKind
from app.errors import NotFound
from app.hooks import on_generation_succeeded
from app.sandbox.results import EXPECTED_KIND, SANDBOX_RESULTS, apply_sandbox_result

log = get_logger("api.results")

KIND_MANIFEST = "manifest"
KIND_TERRAFORM = "terraform"

UNEXPECTED_RESULT = "Generation produced an unexpected result. Please try again."
UNEXPECTED_VALIDATION = "Validation produced an unexpected result. Please try again."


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


_GENERATION = (GenerationStarted, GenerationSucceeded, GenerationFailed)
_VALIDATION = (ValidationStarted, ValidationFinished, ValidationFailed)
_PACKAGE = (PackageStarted, PackageSucceeded, PackageFailed)
_DIAGRAM = (DiagramStarted, DiagramSucceeded, DiagramFailed)


def apply_result(
    db: Database,
    result: Result,
    *,
    store: ArtifactReader | None = None,
    on_succeeded: Callable[[TenantRepositories, Any], None] = on_generation_succeeded,
) -> Applied:
    with db.system() as system:
        owner = system.jobs.owner_of(result.job_id)
    if owner is None:
        return Applied.UNKNOWN_JOB
    if isinstance(result, SANDBOX_RESULTS):
        if owner.kind != EXPECTED_KIND[type(result)]:
            log.error("result does not match its job's kind", job_id=str(result.job_id))
            return Applied.UNKNOWN_JOB
        with db.system_tenant(owner.partner_id) as repos:
            changed = apply_sandbox_result(repos, result)
        return Applied.APPLIED if changed else Applied.DUPLICATE

    # A result must match the kind of the job it names. A mismatched one is left on the queue.
    expected_kind = (
        JobKind.GENERATE
        if isinstance(result, _GENERATION)
        else JobKind.VALIDATE
        if isinstance(result, _VALIDATION)
        else JobKind.DIAGRAM
        if isinstance(result, _DIAGRAM)
        else JobKind.PACKAGE
    )
    if owner.kind != expected_kind.value:
        log.error("result does not match its job's kind", job_id=str(result.job_id))
        return Applied.UNKNOWN_JOB

    report: _ReportCheck | None = None
    if isinstance(result, ValidationFinished):
        # Read and check the report before the transaction: S3 is not called inside it.
        report = _check_report(db, owner.partner_id, result, store)

    with db.system_tenant(owner.partner_id) as repos:
        job = repos.generation_jobs.get(result.job_id)
        version = repos.project_versions.get(job.project_version_id)
        ctx = _Context(repos, owner.partner_id, job.id, version, job.created_at)
        if isinstance(result, GenerationStarted):
            applied = _started(ctx)
        elif isinstance(result, GenerationSucceeded):
            applied = _succeeded(ctx, result, on_succeeded)
        elif isinstance(result, GenerationFailed):
            applied = _failed(ctx, result.message, code=result.code)
        elif isinstance(result, ValidationStarted):
            applied = _validation_started(ctx)
        elif isinstance(result, ValidationFinished):
            assert report is not None  # noqa: S101 - set above for this result type
            applied = _validation_finished(ctx, result, report)
        elif isinstance(result, ValidationFailed):
            applied = _validation_failed(ctx, result)
        elif isinstance(result, PackageStarted):
            applied = _package_started(ctx)
        elif isinstance(result, PackageSucceeded):
            applied = _package_succeeded(ctx, result)
        elif isinstance(result, PackageFailed):
            applied = _package_failed(ctx, result)
        elif isinstance(result, DiagramStarted):
            applied = _diagram_started(ctx)
        elif isinstance(result, DiagramSucceeded):
            applied = _diagram_succeeded(ctx, result)
        else:
            applied = _diagram_failed(ctx, result)

    if ctx.finished_as is not None:  # committed: count it once
        name = (
            "GenerationJobs"
            if isinstance(result, _GENERATION)
            else "ValidationJobs"
            if isinstance(result, _VALIDATION)
            else "DiagramJobs"
            if isinstance(result, _DIAGRAM)
            else "PackageJobs"
        )
        metrics.emit(name, dimensions={"Outcome": ctx.finished_as})
        metrics.emit(
            name.replace("Jobs", "JobDuration"),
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


# -- validation ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ReportCheck:
    """The outcome of reading the validator's report: the parsed report, or why it was refused."""

    report: ValidationReport | None
    problem: str | None = None


def _check_report(
    db: Database,
    partner_id: uuid.UUID,
    result: ValidationFinished,
    store: ArtifactReader | None,
) -> _ReportCheck:
    """Fetch and verify the report a validation result names.

    Refused (the job is failed) when the key is not this job's own report path, the bytes do not
    match the recorded hash, the report is not valid, it names another manifest than the version
    was generated with, or its results differ from the result message. An unreachable bucket
    raises, so the message is redelivered and tried again.
    """
    with db.system_tenant(partner_id) as repos:
        job = repos.generation_jobs.get(result.job_id)
        version = repos.project_versions.get(job.project_version_id)
        manifests = repos.artifacts.list_for_version(version.id, pipeline.KIND_MANIFEST)
        prefix = artifact_prefix(partner_id, version.project_id, version.number)
        manifest_sha = manifests[-1].sha256 if manifests else None
    expected_key = pipeline.validation_report_key(prefix, result.job_id)
    if result.report.key != expected_key or manifest_sha is None:
        return _ReportCheck(None, "the report is not at this job's path")
    if store is None:
        raise ArtifactUnavailable("no artifact store is configured")
    try:
        body = store.read(partner_id, result.report.key)
    except NotFound:
        return _ReportCheck(None, "the report does not exist")
    if hashlib.sha256(body).hexdigest() != result.report.sha256:
        return _ReportCheck(None, "the report does not match its recorded hash")
    try:
        report = ValidationReport.model_validate_json(body)
    except ValidationError:
        return _ReportCheck(None, "the report is not valid")
    if report.manifest_sha256 != manifest_sha:
        return _ReportCheck(None, "the report is for a different set of files")
    if report.results != result.results:
        return _ReportCheck(None, "the report disagrees with the result")
    return _ReportCheck(report)


def _validation_started(ctx: _Context) -> Applied:
    if not ctx.repos.generation_jobs.mark_running(ctx.job_id):
        return Applied.DUPLICATE
    _audit(ctx, "validation.started")
    return Applied.APPLIED


def _validation_failed(ctx: _Context, result: ValidationFailed) -> Applied:
    if not ctx.repos.generation_jobs.mark_failed(ctx.job_id, result.message):
        return Applied.DUPLICATE
    _audit(ctx, "validation.failed", code=result.code)
    ctx.finished_as = "failed"
    return Applied.APPLIED


def _validation_finished(
    ctx: _Context, result: ValidationFinished, checked: _ReportCheck
) -> Applied:
    repos, version = ctx.repos, ctx.version
    if checked.report is None:
        log.error("validation report refused", job_id=str(ctx.job_id), reason=checked.problem)
        if not repos.generation_jobs.mark_failed(ctx.job_id, UNEXPECTED_VALIDATION):
            return Applied.DUPLICATE
        _audit(ctx, "validation.failed", code="invalid_report")
        ctx.finished_as = "failed"
        return Applied.APPLIED

    if not repos.generation_jobs.mark_succeeded(ctx.job_id):
        return Applied.DUPLICATE
    runs = repos.validation_runs.record(version.id, ctx.job_id, result.results)
    stored = repos.validation_findings.add_many(version.id, runs, checked.report.findings)
    repos.artifacts.add_artifact(
        version.id, pipeline.KIND_VALIDATION_REPORT, result.report.key, result.report.sha256
    )
    # The gate is computed here from the four results, never taken from the report's own field.
    gate = terraform_gate(result.results)
    _audit(
        ctx,
        "validation.finished",
        gate_passed=gate.passed,
        findings=stored,
        statuses={r.tool: r.status for r in result.results},
    )
    pipeline.maybe_enqueue_package(repos, version)
    ctx.finished_as = "succeeded"
    return Applied.APPLIED


# -- packaging -----------------------------------------------------------------------------

UNEXPECTED_PACKAGE = "The package could not be built. Please try again."


def _package_started(ctx: _Context) -> Applied:
    if not ctx.repos.generation_jobs.mark_running(ctx.job_id):
        return Applied.DUPLICATE
    _audit(ctx, "package.started")
    return Applied.APPLIED


def _package_failed(ctx: _Context, result: PackageFailed) -> Applied:
    if not ctx.repos.generation_jobs.mark_failed(ctx.job_id, result.message):
        return Applied.DUPLICATE
    _audit(ctx, "package.failed", code=result.code)
    ctx.finished_as = "failed"
    return Applied.APPLIED


def _package_succeeded(ctx: _Context, result: PackageSucceeded) -> Applied:
    repos, version = ctx.repos, ctx.version
    expected = base_package_key(ctx.partner_id, version.project_id, version.number)
    if result.package.key != expected:
        log.error("package result names an object outside the job's prefix", job_id=str(ctx.job_id))
        if not repos.generation_jobs.mark_failed(ctx.job_id, UNEXPECTED_PACKAGE):
            return Applied.DUPLICATE
        _audit(ctx, "package.failed", code="invalid_result")
        ctx.finished_as = "failed"
        return Applied.APPLIED
    if not repos.generation_jobs.mark_succeeded(ctx.job_id):
        return Applied.DUPLICATE
    repos.artifacts.add_artifact(
        version.id, pipeline.KIND_PACKAGE_BASE, result.package.key, result.package.sha256
    )
    _audit(ctx, "package.succeeded", size_bytes=result.size_bytes)
    ctx.finished_as = "succeeded"
    return Applied.APPLIED


# -- diagrams ------------------------------------------------------------------------------

UNEXPECTED_DIAGRAM = "The diagram could not be rendered. Please try again."


def _diagram_started(ctx: _Context) -> Applied:
    if not ctx.repos.generation_jobs.mark_running(ctx.job_id):
        return Applied.DUPLICATE
    _audit(ctx, "diagram.started")
    return Applied.APPLIED


def _diagram_failed(ctx: _Context, result: DiagramFailed) -> Applied:
    if not ctx.repos.generation_jobs.mark_failed(ctx.job_id, result.message):
        return Applied.DUPLICATE
    _audit(ctx, "diagram.failed", code=result.code)
    ctx.finished_as = "failed"
    return Applied.APPLIED


def _diagram_succeeded(ctx: _Context, result: DiagramSucceeded) -> Applied:
    """Record the diagram's files and what its checks found.

    The job succeeds when the files were written, even if validation or parity failed: those are
    recorded on the diagram row, and a failed check closes the export gate (it is not a job
    error). The files must sit at the version's own diagram keys.
    """
    repos, version = ctx.repos, ctx.version
    drawio_key, svg_key = diagram_keys(ctx.partner_id, version.project_id, version.number)
    if (result.drawio.key, result.svg.key) != (drawio_key, svg_key):
        log.error("diagram result names objects outside the job's prefix", job_id=str(ctx.job_id))
        if not repos.generation_jobs.mark_failed(ctx.job_id, UNEXPECTED_DIAGRAM):
            return Applied.DUPLICATE
        _audit(ctx, "diagram.failed", code="invalid_result")
        ctx.finished_as = "failed"
        return Applied.APPLIED

    if not repos.generation_jobs.mark_succeeded(ctx.job_id):
        return Applied.DUPLICATE
    repos.diagrams.add_result(
        version.id,
        ctx.job_id,
        drawio_key=drawio_key,
        drawio_sha256=result.drawio.sha256,
        svg_key=svg_key,
        svg_sha256=result.svg.sha256,
        validation_passed=result.validation == "passed",
        parity_passed=result.parity == "passed",
        mismatches=[m.model_dump(mode="json") for m in result.mismatches],
        validation_problems=list(result.validation_problems),
    )
    _audit(
        ctx,
        "diagram.finished",
        validation=result.validation,
        parity=result.parity,
        mismatches=len(result.mismatches),
        nodes=result.node_count,
    )
    # Whichever of the Terraform gate and the diagram result arrives second queues the package.
    pipeline.maybe_enqueue_package(repos, version)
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
        store: ArtifactReader | None = None,
        wait_seconds: int = 10,
        batch_size: int = 10,
    ) -> None:
        self._db = db
        self._store = store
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
            outcome = apply_result(self._db, result, store=self._store)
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
        return apply_result(self._db, failed, store=self._store)
