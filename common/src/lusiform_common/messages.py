"""Queue message contracts shared by the API and the worker.

One definition for both sides, so a message the API writes is exactly what the worker reads
and the reverse. Every model forbids unknown fields: a message cannot carry anything the
contract does not name, which is how intake notes and secrets are kept out of the queues
(generation-pipeline requirement 1.4).

Jobs queue (API -> worker):  `GenerateJob`.
Results queue (worker -> API): `GenerationStarted`, `GenerationSucceeded`, `GenerationFailed`.

The worker has no database access, so everything it needs is in the job, and everything the
API records comes back in a result. The API never trusts a result's identifiers: it finds the
job by `job_id` and takes the partner, project and version from its own row.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

JOBS_QUEUE = "jobs"

_SHA256 = r"^[0-9a-f]{64}$"
_SEMVER = r"^\d+\.\d+\.\d+$"
_TEMPLATE = r"^[a-z][a-z0-9_-]{0,49}$"
_REGION = r"^[a-z]{2}(-[a-z]+)+-\d$"


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Display(_Message):
    """Names shown in the generated README only. Escaped for Markdown by the renderer and
    never used in a file path or resource name."""

    project_name: Annotated[str, Field(min_length=1, max_length=200)]
    customer_name: Annotated[str, Field(min_length=1, max_length=200)]


class GenerateJob(_Message):
    """Build the architecture graph and Terraform project for one project version."""

    type: Literal["generate"] = "generate"
    job_id: uuid.UUID
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    template: Annotated[str, Field(pattern=_TEMPLATE)]
    template_version: Annotated[str, Field(pattern=_SEMVER)]
    region: Annotated[str, Field(pattern=_REGION)]
    parameters: dict[str, dict[str, Any]]
    display: Display


class StoredObject(_Message):
    key: Annotated[str, Field(min_length=1, max_length=1024)]
    sha256: Annotated[str, Field(pattern=_SHA256)]


class GenerationStarted(_Message):
    type: Literal["generation.started"] = "generation.started"
    job_id: uuid.UUID


class GenerationSucceeded(_Message):
    type: Literal["generation.succeeded"] = "generation.succeeded"
    job_id: uuid.UUID
    graph: StoredObject
    manifest: StoredObject
    # `key` is the folder holding the project files; `sha256` hashes the manifest's file list.
    terraform: StoredObject
    file_count: Annotated[int, Field(ge=1)]


class GenerationFailed(_Message):
    type: Literal["generation.failed"] = "generation.failed"
    job_id: uuid.UUID
    # A short machine-readable reason, and a message that is safe to show a consultant.
    code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]


GenerationResult = Annotated[
    GenerationStarted | GenerationSucceeded | GenerationFailed, Field(discriminator="type")
]
_RESULTS: TypeAdapter[GenerationResult] = TypeAdapter(GenerationResult)


def parse_result(body: str) -> GenerationStarted | GenerationSucceeded | GenerationFailed:
    """Parse a results-queue message body. Raises `pydantic.ValidationError` if it is invalid."""
    return _RESULTS.validate_json(body)


def artifact_prefix(partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int) -> str:
    """The folder one version's artifacts live in. The partner id is always the first part."""
    return f"{partner_id}/{project_id}/v{version_number}/"
