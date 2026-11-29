"""The `validate` job: check a stored project's files, run the four validators, report.

Steps, in order, each of which stops the job on failure:

1. Fetch `manifest.json` and check it hashes to the value the API recorded at generation.
2. Fetch every file the manifest lists and check each file's sha256. A file that differs from
   the manifest is never validated (`files_modified`).
3. Check the installed tool versions equal the template's pins (`tool_version_mismatch`).
4. Run the four tools and write a deterministic `validation-report.json`.

The worker has no database and no network. It reads the artifact bucket and writes the report
back to it, then sends the per-tool results to the results queue.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from lusiform_common import get_logger
from lusiform_common.messages import (
    StoredObject,
    ValidateJob,
    ValidationFailed,
    ValidationFinished,
    ValidationStarted,
    artifact_prefix,
)
from lusiform_common.validation import (
    REPORT_SCHEMA,
    TOOLS,
    Finding,
    ReportGate,
    ToolResult,
    ValidationReport,
    terraform_gate,
)
from pydantic import BaseModel, ValidationError

from app import severity as severity_map
from app.config import WorkerSettings
from app.job_errors import JobFailure, TransientError, retry_or_give_up
from app.jobs import Job
from app.object_io import MAX_OBJECT_BYTES, ObjectIO
from app.validation import tools

log = get_logger("worker.validation")

JOB_TYPE = "validate"
REPORT_NAME = "validation-report.json"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
MAX_FILES = 500
MAX_FILE_BYTES = MAX_OBJECT_BYTES

Runner = Callable[..., tuple[list[ToolResult], list[Finding], bool]]


class ObjectStore(Protocol):
    def get_object(self, **kwargs: Any) -> Any: ...
    def put_object(self, **kwargs: Any) -> Any: ...


class ResultQueue(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


def build_report(
    job: ValidateJob,
    results: list[ToolResult],
    findings: list[Finding],
    truncated: bool,
) -> bytes:
    """The report. No timestamps and no durations, so the same project gives the same bytes."""
    gate = terraform_gate(results)
    report = ValidationReport(
        schema=REPORT_SCHEMA,
        template=job.template,
        template_version=job.template_version,
        manifest_sha256=job.manifest_sha256,
        gate=ReportGate(passed=gate.passed, reasons=list(gate.reasons)),
        results=results,
        findings=findings,
        findings_truncated=truncated,
    )
    document = report.model_dump(mode="json", by_alias=True)
    return (json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


class ValidationHandler:
    """`Handler` for `type == "validate"` jobs."""

    def __init__(
        self,
        settings: WorkerSettings,
        store: ObjectStore,
        results: ResultQueue,
        results_queue_url: str,
        *,
        runner: Runner = tools.run_all,
        version_detector: Callable[[Path], dict[str, str]] = tools.detect_versions,
    ) -> None:
        if not settings.artifact_bucket:
            raise ValueError("ARTIFACT_BUCKET is required to validate projects")
        self._settings = settings
        self._bucket = settings.artifact_bucket
        self._io = ObjectIO(store, settings.artifact_bucket)
        self._results = results
        self._results_url = results_queue_url
        self._runner = runner
        self._detect = version_detector

    def __call__(self, job: Job) -> None:
        try:
            request = ValidateJob.model_validate(dict(job.payload))
        except ValidationError:
            self._publish(
                ValidationFailed(
                    job_id=job.job_id,
                    code="invalid_job",
                    message="The validation request was malformed.",
                )
            )
            return

        log.info("validation started", job_id=str(request.job_id), attempt=job.receive_count)
        self._publish(ValidationStarted(job_id=request.job_id))
        try:
            finished = self._validate(request)
        except JobFailure as failure:
            log.warning("validation failed", job_id=str(request.job_id), code=failure.code)
            self._publish(
                ValidationFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except TransientError:
            retry_or_give_up(job, self._settings, give_up=lambda: self._give_up(request))
            return
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("validation crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                ValidationFailed(
                    job_id=request.job_id,
                    code="internal_error",
                    message="Validation failed unexpectedly. Please try again.",
                )
            )
            return
        self._publish(finished)
        log.info("validation finished", job_id=str(request.job_id))

    # -- the work ------------------------------------------------------------------------

    def _validate(self, request: ValidateJob) -> ValidationFinished:
        template_dir = self._template_dir(request)
        pins = self._pins(template_dir)
        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)

        manifest_bytes = self._get(f"{prefix}manifest.json")
        if hashlib.sha256(manifest_bytes).hexdigest() != request.manifest_sha256:
            raise JobFailure(
                "manifest_mismatch", "The stored manifest does not match the generated project."
            )
        files = self._files(prefix, manifest_bytes)

        with tempfile.TemporaryDirectory(prefix="lusiform-version-") as scratch:
            versions = self._detect(Path(scratch))
        for tool in TOOLS:
            wanted = pins.get("terraform" if tool.startswith("terraform") else tool)
            if versions.get(tool) != wanted:
                raise JobFailure(
                    "tool_version_mismatch",
                    "The validator tools do not match the versions this template requires.",
                )
        try:
            severities = severity_map.for_checkov(pins["checkov"])
        except severity_map.SeverityMapError as exc:
            raise JobFailure(
                "tool_version_mismatch",
                "The severity map does not match the installed Checkov.",
            ) from exc

        results, findings, truncated = self._runner(
            files,
            template_dir=template_dir,
            versions=versions,
            timeouts=tools.Timeouts(
                fmt=self._settings.fmt_timeout_seconds,
                validate=self._settings.validate_timeout_seconds,
                tflint=self._settings.tflint_timeout_seconds,
                checkov=self._settings.checkov_timeout_seconds,
            ),
            severities=severities,
        )
        report = build_report(request, results, findings, truncated)
        key = f"{prefix}validation/{request.job_id}/{REPORT_NAME}"
        self._put(key, report, "application/json")
        return ValidationFinished(
            job_id=request.job_id,
            results=results,
            report=StoredObject(key=key, sha256=hashlib.sha256(report).hexdigest()),
        )

    def _template_dir(self, request: ValidateJob) -> Path:
        root = self._settings.templates_dir.resolve()
        candidate = (root / request.template / request.template_version).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_dir():
            raise JobFailure(
                "template_unavailable", "The template version is not available on this worker."
            )
        return candidate

    @staticmethod
    def _pins(template_dir: Path) -> dict[str, str]:
        try:
            pins = json.loads((template_dir / "template.json").read_text())["tools"]
            return {str(k): str(v) for k, v in pins.items()}
        except (OSError, json.JSONDecodeError, KeyError, AttributeError) as exc:
            raise JobFailure(
                "template_unavailable", "The template version could not be read."
            ) from exc

    def _files(self, prefix: str, manifest_bytes: bytes) -> dict[str, bytes]:
        try:
            listed = json.loads(manifest_bytes)["files"]
            if not isinstance(listed, dict) or not 0 < len(listed) <= MAX_FILES:
                raise ValueError
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
            raise JobFailure("manifest_mismatch", "The stored manifest is not valid.") from exc
        files: dict[str, bytes] = {}
        for path, expected in sorted(listed.items()):
            if (
                not isinstance(path, str)
                or ".." in path
                or not _SAFE_PATH.fullmatch(path)
                or not isinstance(expected, str)
            ):
                raise JobFailure("manifest_mismatch", "The stored manifest is not valid.")
            content = self._get(f"{prefix}terraform/{path}")
            if hashlib.sha256(content).hexdigest() != expected:
                raise JobFailure(
                    "files_modified", "A project file does not match its recorded hash."
                )
            files[path] = content
        return files

    def _get(self, key: str) -> bytes:
        return self._io.get(key)

    def _put(self, key: str, body: bytes, content_type: str) -> None:
        self._io.put(key, body, content_type)

    def _give_up(self, request: ValidateJob) -> None:
        log.error("validation gave up after transient errors", job_id=str(request.job_id))
        self._publish(
            ValidationFailed(
                job_id=request.job_id,
                code="storage_unavailable",
                message="Artifact storage was unavailable after several attempts. "
                "Please try again later.",
            )
        )

    def _publish(self, message: BaseModel) -> None:
        self._results.send_message(
            QueueUrl=self._results_url, MessageBody=message.model_dump_json()
        )
