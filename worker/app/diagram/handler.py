"""The `diagram` job: render a version's diagram from its stored graph and check it.

Inputs are read from the artifact bucket and checked before use: the manifest against the hash the
API recorded at generation, every project file against the manifest, and the graph against the
graph hash. Nothing is taken from the message but identifiers and those hashes; there is no field
for diagram XML, positions or layout, so none can be supplied.

The job succeeds when it wrote both files, even if the diagram fails validation or parity: the
result says which checks passed, and the API records them (a failed check blocks export; it is not
a failed job). The job fails only when it could not do the work at all.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Protocol

from lusiform_common import get_logger
from lusiform_common.messages import (
    DiagramFailed,
    DiagramJob,
    DiagramStarted,
    DiagramSucceeded,
    StoredObject,
    artifact_prefix,
    diagram_keys,
)
from pydantic import BaseModel, ValidationError

from app.config import WorkerSettings
from app.diagram.build import build_diagram
from app.diagram.layout import LayoutError
from app.diagram.parity import TerraformParseError
from app.graph import GraphError, graph_sha256
from app.job_errors import JobFailure, TransientError, retry_or_give_up
from app.jobs import Job
from app.object_io import ObjectIO, ObjectStore

log = get_logger("worker.diagram")

JOB_TYPE = "diagram"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
MAX_FILES = 500


class ResultQueue(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


class DiagramHandler:
    """`Handler` for `type == "diagram"` jobs."""

    def __init__(
        self,
        settings: WorkerSettings,
        store: ObjectStore,
        results: ResultQueue,
        results_queue_url: str,
    ) -> None:
        if not settings.artifact_bucket:
            raise ValueError("ARTIFACT_BUCKET is required to render diagrams")
        self._settings = settings
        self._io = ObjectIO(store, settings.artifact_bucket)
        self._results = results
        self._results_url = results_queue_url

    def __call__(self, job: Job) -> None:
        try:
            request = DiagramJob.model_validate(dict(job.payload))
        except ValidationError:
            self._publish(
                DiagramFailed(
                    job_id=job.job_id,
                    code="invalid_job",
                    message="The diagram request was malformed.",
                )
            )
            return

        log.info("diagram started", job_id=str(request.job_id), attempt=job.receive_count)
        self._publish(DiagramStarted(job_id=request.job_id))
        try:
            done = self._render(request)
        except JobFailure as failure:
            log.warning("diagram failed", job_id=str(request.job_id), code=failure.code)
            self._publish(
                DiagramFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except TransientError:
            retry_or_give_up(job, self._settings, give_up=lambda: self._give_up(request))
            return
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("diagram crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                DiagramFailed(
                    job_id=request.job_id,
                    code="internal_error",
                    message="The diagram could not be rendered. Please try again.",
                )
            )
            return
        self._publish(done)
        log.info(
            "diagram finished",
            job_id=str(request.job_id),
            validation=done.validation,
            parity=done.parity,
            mismatches=len(done.mismatches),
        )

    # -- the work ------------------------------------------------------------------------

    def _render(self, request: DiagramJob) -> DiagramSucceeded:
        template_dir = self._template_dir(request)
        try:
            inventory = json.loads((template_dir / "inventory.json").read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise JobFailure(
                "template_unavailable", "The template version could not be read."
            ) from exc

        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)
        manifest_bytes = self._io.get(f"{prefix}manifest.json")
        if hashlib.sha256(manifest_bytes).hexdigest() != request.manifest_sha256:
            raise JobFailure(
                "manifest_mismatch", "The stored manifest does not match the generated project."
            )
        files = self._files(prefix, manifest_bytes)

        graph_bytes = self._io.get(f"{prefix}graph.json")
        try:
            graph = json.loads(graph_bytes)
            if graph_sha256(graph) != request.graph_sha256:
                raise ValueError
        except (json.JSONDecodeError, ValueError, GraphError) as exc:
            raise JobFailure(
                "graph_mismatch", "The stored graph does not match the generated project."
            ) from exc

        try:
            diagram = build_diagram(graph, files, inventory)
        except (LayoutError, TerraformParseError, KeyError) as exc:
            raise JobFailure("render_failed", "The diagram could not be rendered.") from exc

        drawio_key, svg_key = diagram_keys(
            request.partner_id, request.project_id, request.version_number
        )
        self._io.put(drawio_key, diagram.drawio, "application/xml")
        self._io.put(svg_key, diagram.svg, "image/svg+xml")
        return DiagramSucceeded(
            job_id=request.job_id,
            drawio=StoredObject(key=drawio_key, sha256=hashlib.sha256(diagram.drawio).hexdigest()),
            svg=StoredObject(key=svg_key, sha256=hashlib.sha256(diagram.svg).hexdigest()),
            validation="passed" if not diagram.validation_problems else "failed",
            parity="passed" if diagram.parity == "passed" else "failed",
            validation_problems=diagram.validation_problems,
            mismatches=diagram.mismatches,
            node_count=diagram.node_count,
        )

    def _template_dir(self, request: DiagramJob) -> Path:
        root = self._settings.templates_dir.resolve()
        candidate = (root / request.template / request.template_version).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_dir():
            raise JobFailure(
                "template_unavailable", "The template version is not available on this worker."
            )
        return candidate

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
            content = self._io.get(f"{prefix}terraform/{path}")
            if hashlib.sha256(content).hexdigest() != expected:
                raise JobFailure(
                    "files_modified", "A project file does not match its recorded hash."
                )
            files[path] = content
        return files

    def _give_up(self, request: DiagramJob) -> None:
        log.error("diagram gave up after transient errors", job_id=str(request.job_id))
        self._publish(
            DiagramFailed(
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
