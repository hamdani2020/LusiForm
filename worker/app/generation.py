"""The generation job handler.

For one project version it builds the architecture graph, renders the Terraform project and
uploads graph, project files and manifest to the artifact bucket, then reports to the API
through the results queue. The worker has no database access (security.md): the job message
carries everything it needs, and the API records the outcome.

Failure handling:

- A *deterministic* failure (bad parameters, a template version the image does not have, a
  render error) cannot succeed on retry. A `failed` result is published and the message is
  deleted.
- A *transient* failure (S3 throttling or a timeout) is retried: the message is hidden for a
  back-off and delivered again, up to `max_attempts` deliveries. On the last one a `failed`
  result is published and the message is left on the queue, where SQS moves it to the
  dead-letter queue (the queue's `maxReceiveCount` equals `max_attempts`; both are 3).
- Results are safe to repeat: the API ignores a result for a job that already finished, and
  a re-run uploads identical bytes to the same keys.

Messages carry no intake notes (the contract forbids unknown fields). Log lines carry job
and version identifiers only, never parameter values or display names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common import get_logger
from lusiform_common.messages import (
    GenerateJob,
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    StoredObject,
    artifact_prefix,
)
from pydantic import BaseModel, ValidationError
from template_tools.schema import SchemaError, load_schema, validate_parameters

from app.config import WorkerSettings
from app.graph import GraphError, build_graph, canonical_bytes, graph_sha256
from app.jobs import Job, LeaveOnQueue, RetryLater
from app.render import (
    RenderError,
    build_manifest,
    name_prefix_for,
    project_sha256,
    render_project,
    sha256_hex,
)

log = get_logger("worker.generation")

JOB_TYPE = "generate"
_MAX_BACKOFF_SECONDS = 900
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
_TRANSIENT_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "SlowDown",
        "RequestTimeout",
        "RequestLimitExceeded",
        "ServiceUnavailable",
        "InternalError",
        "InternalFailure",
        "500",
        "503",
    }
)


class TransientError(Exception):
    """Something that may work on the next try (throttling, a timeout)."""


class JobFailure(Exception):  # noqa: N818 - domain name
    """The job cannot succeed. `code` is machine-readable; `message` is safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


class ObjectStore(Protocol):
    def put_object(self, **kwargs: Any) -> Any: ...


class ResultQueue(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


class GenerationHandler:
    """`Handler` for `type == "generate"` jobs."""

    def __init__(
        self,
        settings: WorkerSettings,
        store: ObjectStore,
        results: ResultQueue,
        results_queue_url: str,
    ) -> None:
        if not settings.artifact_bucket:
            raise ValueError("ARTIFACT_BUCKET is required to generate projects")
        self._settings = settings
        self._bucket = settings.artifact_bucket
        self._store = store
        self._results = results
        self._results_url = results_queue_url

    # -- entry point ---------------------------------------------------------------------

    def __call__(self, job: Job) -> None:
        try:
            request = GenerateJob.model_validate(dict(job.payload))
        except ValidationError:
            # The envelope was valid enough to name a job, but the body breaks the contract.
            self._publish(
                GenerationFailed(
                    job_id=job.job_id,
                    code="invalid_job",
                    message="The generation request was malformed.",
                )
            )
            return

        log.info("generation started", job_id=str(request.job_id), attempt=job.receive_count)
        self._publish(GenerationStarted(job_id=request.job_id))
        try:
            result = self._generate(request)
        except JobFailure as failure:
            log.warning("generation failed", job_id=str(request.job_id), code=failure.code)
            self._publish(
                GenerationFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except TransientError:
            self._retry_or_give_up(job, request)
            return  # unreachable: _retry_or_give_up always raises
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("generation crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                GenerationFailed(
                    job_id=request.job_id,
                    code="internal_error",
                    message="Generation failed unexpectedly. Please try again.",
                )
            )
            return
        self._publish(result)
        log.info("generation succeeded", job_id=str(request.job_id))

    def _retry_or_give_up(self, job: Job, request: GenerateJob) -> None:
        if job.receive_count >= self._settings.max_attempts:
            log.error(
                "generation gave up after transient errors",
                job_id=str(request.job_id),
                attempts=job.receive_count,
            )
            self._publish(
                GenerationFailed(
                    job_id=request.job_id,
                    code="storage_unavailable",
                    message="Artifact storage was unavailable after several attempts. "
                    "Please try again later.",
                )
            )
            raise LeaveOnQueue("attempts exhausted; SQS moves the message to the dead-letter queue")
        delay = min(
            self._settings.retry_backoff_seconds * 2 ** (job.receive_count - 1),
            _MAX_BACKOFF_SECONDS,
        )
        raise RetryLater(delay)

    # -- the work ------------------------------------------------------------------------

    def _generate(self, request: GenerateJob) -> GenerationSucceeded:
        template_dir = self._template_dir(request)
        try:
            schema = load_schema(template_dir / "schema.json")
            inventory = json.loads((template_dir / "inventory.json").read_text())
        except (OSError, json.JSONDecodeError, SchemaError) as exc:
            raise JobFailure(
                "template_unavailable", "The template version could not be read."
            ) from exc

        if validate_parameters(schema, request.parameters):
            # The messages name parameters and bounds; none is echoed (no values in logs).
            raise JobFailure(
                "invalid_parameters", "The parameters do not match the template schema."
            )

        try:
            graph = build_graph(
                inventory,
                request.parameters,
                region=request.region,
                template_version=request.template_version,
            )
            files = render_project(
                graph,
                template_dir,
                name_prefix=name_prefix_for(request.project_id),
                project_name=request.display.project_name,
                customer_name=request.display.customer_name,
            )
            manifest = build_manifest(graph, files)
        except (GraphError, RenderError, KeyError) as exc:
            raise JobFailure("render_failed", "The project could not be rendered.") from exc

        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)
        for path, content in files.items():
            if ".." in path or not _SAFE_PATH.fullmatch(path):
                raise JobFailure("render_failed", "The project could not be rendered.")
            self._put(f"{prefix}terraform/{path}", content, "text/plain; charset=utf-8")
        graph_bytes = canonical_bytes(graph)
        self._put(f"{prefix}graph.json", graph_bytes, "application/json")
        # The manifest goes last: its presence says every other object was written.
        self._put(f"{prefix}manifest.json", manifest, "application/json")

        return GenerationSucceeded(
            job_id=request.job_id,
            graph=StoredObject(key=f"{prefix}graph.json", sha256=graph_sha256(graph)),
            manifest=StoredObject(key=f"{prefix}manifest.json", sha256=sha256_hex(manifest)),
            terraform=StoredObject(key=f"{prefix}terraform/", sha256=project_sha256(files)),
            file_count=len(files),
        )

    def _template_dir(self, request: GenerateJob) -> Path:
        root = self._settings.templates_dir.resolve()
        candidate = (root / request.template / request.template_version).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_dir():
            raise JobFailure(
                "template_unavailable", "The template version is not available on this worker."
            )
        return candidate

    def _put(self, key: str, body: bytes, content_type: str) -> None:
        try:
            self._store.put_object(
                Bucket=self._bucket, Key=key, Body=body, ContentType=content_type
            )
        except ClientError as exc:
            error = exc.response.get("Error", {})
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
            if error.get("Code") in _TRANSIENT_CODES or int(status) >= 500:
                raise TransientError from exc
            raise JobFailure("storage_rejected", "Artifact storage rejected the upload.") from exc
        except BotoCoreError as exc:  # connection errors, timeouts
            raise TransientError from exc

    def _publish(self, message: BaseModel) -> None:
        self._results.send_message(
            QueueUrl=self._results_url, MessageBody=message.model_dump_json()
        )
