"""The `package` job: build a version's base package, a deterministic zip.

The base package holds the rendered Terraform project (under `terraform/`), the manifest and the
validation report. The job runs only for a version that passed the export gate, and checks that
itself instead of trusting the message:

1. the manifest hashes to the value the API recorded at generation, and every file matches the
   manifest;
2. the validation report matches the hash in the message, is for the same manifest, and its own
   results pass `terraform_gate` (a report that does not pass is refused, whatever the message
   says).

The zip is byte-identical for the same inputs (`lusiform_common.packaging.build_zip`), its name
holds only the project id and version number, and its SHA-256 is reported back. Neither a
project name nor any intake text is ever used in an entry name.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Protocol

from lusiform_common import get_logger
from lusiform_common.messages import (
    PackageFailed,
    PackageJob,
    PackageStarted,
    PackageSucceeded,
    StoredObject,
    artifact_prefix,
    base_package_key,
)
from lusiform_common.packaging import UnsafeEntry, build_zip
from lusiform_common.validation import ValidationReport, terraform_gate
from pydantic import BaseModel, ValidationError

from app.config import WorkerSettings
from app.job_errors import JobFailure, TransientError, retry_or_give_up
from app.jobs import Job
from app.object_io import ObjectIO, ObjectStore

log = get_logger("worker.packaging")

JOB_TYPE = "package"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
MAX_FILES = 500


class ResultQueue(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


class PackageHandler:
    """`Handler` for `type == "package"` jobs."""

    def __init__(
        self,
        settings: WorkerSettings,
        store: ObjectStore,
        results: ResultQueue,
        results_queue_url: str,
    ) -> None:
        if not settings.artifact_bucket:
            raise ValueError("ARTIFACT_BUCKET is required to build packages")
        self._settings = settings
        self._io = ObjectIO(store, settings.artifact_bucket)
        self._results = results
        self._results_url = results_queue_url

    def __call__(self, job: Job) -> None:
        try:
            request = PackageJob.model_validate(dict(job.payload))
        except ValidationError:
            self._publish(
                PackageFailed(
                    job_id=job.job_id, code="invalid_job", message="The package request was bad."
                )
            )
            return

        log.info("package started", job_id=str(request.job_id), attempt=job.receive_count)
        self._publish(PackageStarted(job_id=request.job_id))
        try:
            done = self._build(request)
        except JobFailure as failure:
            log.warning("package failed", job_id=str(request.job_id), code=failure.code)
            self._publish(
                PackageFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except TransientError:
            retry_or_give_up(job, self._settings, give_up=lambda: self._give_up(request))
            return
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("package crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                PackageFailed(
                    job_id=request.job_id,
                    code="internal_error",
                    message="The package could not be built. Please try again.",
                )
            )
            return
        self._publish(done)
        log.info("package built", job_id=str(request.job_id))

    # -- the work ------------------------------------------------------------------------

    def _build(self, request: PackageJob) -> PackageSucceeded:
        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)

        manifest_bytes = self._io.get(f"{prefix}manifest.json")
        if hashlib.sha256(manifest_bytes).hexdigest() != request.manifest_sha256:
            raise JobFailure(
                "manifest_mismatch", "The stored manifest does not match the generated project."
            )
        listed = self._listed(manifest_bytes)

        if not request.report.key.startswith(f"{prefix}validation/"):
            raise JobFailure("report_mismatch", "The validation report is not for this version.")
        report_bytes = self._io.get(request.report.key, limit=5_000_000)
        self._check_report(request, report_bytes)

        entries: dict[str, bytes] = {
            "manifest.json": manifest_bytes,
            "validation-report.json": report_bytes,
        }
        for path, expected in sorted(listed.items()):
            content = self._io.get(f"{prefix}terraform/{path}")
            if hashlib.sha256(content).hexdigest() != expected:
                raise JobFailure(
                    "files_modified", "A project file does not match its recorded hash."
                )
            entries[f"terraform/{path}"] = content

        try:
            body = build_zip(entries)
        except UnsafeEntry as exc:
            raise JobFailure("render_failed", "The package could not be built.") from exc
        key = base_package_key(request.partner_id, request.project_id, request.version_number)
        self._io.put(key, body, "application/zip")
        return PackageSucceeded(
            job_id=request.job_id,
            package=StoredObject(key=key, sha256=hashlib.sha256(body).hexdigest()),
            size_bytes=len(body),
        )

    @staticmethod
    def _listed(manifest_bytes: bytes) -> dict[str, str]:
        try:
            listed = json.loads(manifest_bytes)["files"]
            if not isinstance(listed, dict) or not 0 < len(listed) <= MAX_FILES:
                raise ValueError
            for path, digest in listed.items():
                if (
                    not isinstance(path, str)
                    or ".." in path
                    or not _SAFE_PATH.fullmatch(path)
                    or not isinstance(digest, str)
                ):
                    raise ValueError
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
            raise JobFailure("manifest_mismatch", "The stored manifest is not valid.") from exc
        return {str(k): str(v) for k, v in listed.items()}

    @staticmethod
    def _check_report(request: PackageJob, body: bytes) -> None:
        if hashlib.sha256(body).hexdigest() != request.report.sha256:
            raise JobFailure("report_mismatch", "The validation report does not match its hash.")
        try:
            report = ValidationReport.model_validate_json(body)
        except ValidationError as exc:
            raise JobFailure("report_mismatch", "The validation report is not valid.") from exc
        if report.manifest_sha256 != request.manifest_sha256:
            raise JobFailure("report_mismatch", "The validation report is for other files.")
        # Not taken from the message and not from the report's own `gate` field.
        if not terraform_gate(report.results).passed:
            raise JobFailure("gate_not_passed", "The validation report does not pass the gate.")

    def _give_up(self, request: PackageJob) -> None:
        log.error("package gave up after transient errors", job_id=str(request.job_id))
        self._publish(
            PackageFailed(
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
