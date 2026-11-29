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

from lusiform_common.validation import ToolResult

JOBS_QUEUE = "jobs"
# The validator runs in its own task with no internet, so it has its own queue.
VALIDATION_QUEUE = "validation"
# Sandbox plans and applies run in separate tasks with separate roles, so each has its own queue.
PLAN_QUEUE = "plan"
APPLY_QUEUE = "apply"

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


class ValidateJob(_Message):
    """Run the four validators on a version's rendered project."""

    type: Literal["validate"] = "validate"
    job_id: uuid.UUID
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    template: Annotated[str, Field(pattern=_TEMPLATE)]
    template_version: Annotated[str, Field(pattern=_SEMVER)]
    # The manifest recorded when the project was generated. The validator refuses a manifest
    # that does not hash to this.
    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]


class PackageJob(_Message):
    """Build the deterministic base package for a version that passed the export gate."""

    type: Literal["package"] = "package"
    job_id: uuid.UUID
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    # The validation report to include, from the validation job that passed the gate.
    report: StoredObject


class ValidationStarted(_Message):
    type: Literal["validation.started"] = "validation.started"
    job_id: uuid.UUID


class ValidationFinished(_Message):
    """All four validators ran (some may have failed or errored). The report holds the findings."""

    type: Literal["validation.finished"] = "validation.finished"
    job_id: uuid.UUID
    results: Annotated[list[ToolResult], Field(min_length=1, max_length=8)]
    report: StoredObject


class ValidationFailed(_Message):
    """The validation could not run at all (for example the files do not match the manifest)."""

    type: Literal["validation.failed"] = "validation.failed"
    job_id: uuid.UUID
    code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]


class PackageStarted(_Message):
    type: Literal["package.started"] = "package.started"
    job_id: uuid.UUID


class PackageSucceeded(_Message):
    type: Literal["package.succeeded"] = "package.succeeded"
    job_id: uuid.UUID
    package: StoredObject
    size_bytes: Annotated[int, Field(ge=1)]


class PackageFailed(_Message):
    type: Literal["package.failed"] = "package.failed"
    job_id: uuid.UUID
    code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]


MismatchType = Literal[
    "missing_in_diagram",
    "extra_in_diagram",
    "count_mismatch",
    "edge_without_reference",
    "dangling_edge",
]
MAX_MISMATCHES = 200


class Mismatch(_Message):
    """One difference between the diagram and the rendered Terraform."""

    type: MismatchType
    # The resource or edge, for example `module.compute.aws_lb.this` or `edge:a->b`.
    subject: Annotated[str, Field(min_length=1, max_length=300)]
    # Where it occurs: `terraform`, `diagram` or `both`, with the module when known.
    where: Annotated[str, Field(min_length=1, max_length=300)]


class DiagramJob(_Message):
    """Render, validate and parity-check the diagram of a version, from its stored graph."""

    type: Literal["diagram"] = "diagram"
    job_id: uuid.UUID
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    template: Annotated[str, Field(pattern=_TEMPLATE)]
    template_version: Annotated[str, Field(pattern=_SEMVER)]
    # The manifest and graph recorded at generation. The worker refuses files that differ.
    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    graph_sha256: Annotated[str, Field(pattern=_SHA256)]


class DiagramStarted(_Message):
    type: Literal["diagram.started"] = "diagram.started"
    job_id: uuid.UUID


class DiagramSucceeded(_Message):
    """The files were written. `validation` and `parity` say whether they check out."""

    type: Literal["diagram.succeeded"] = "diagram.succeeded"
    job_id: uuid.UUID
    drawio: StoredObject
    svg: StoredObject
    validation: Literal["passed", "failed"]
    parity: Literal["passed", "failed"]
    validation_problems: Annotated[
        list[Annotated[str, Field(max_length=300)]], Field(max_length=20)
    ]
    mismatches: Annotated[list[Mismatch], Field(max_length=MAX_MISMATCHES)]
    node_count: Annotated[int, Field(ge=0)]


class DiagramFailed(_Message):
    type: Literal["diagram.failed"] = "diagram.failed"
    job_id: uuid.UUID
    code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]


_ACCOUNT = r"^\d{12}$"
_ROLE_ARN = r"^arn:aws:iam::\d{12}:role/[A-Za-z0-9+=,.@_-]{1,64}$"
Variables = dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")], str | int | bool]


class VerifyJob(_Message):
    """Check that the worker can assume one of the partner's two sandbox roles.

    `job_id` is the sandbox account's own id. The external id is not in the message: the worker
    reads it from Secrets Manager.
    """

    type: Literal["verify"] = "verify"
    job_id: uuid.UUID
    partner_id: uuid.UUID
    role: Literal["plan", "apply"]
    account_id: Annotated[str, Field(pattern=_ACCOUNT)]
    role_arn: Annotated[str, Field(pattern=_ROLE_ARN)]
    region: Annotated[str, Field(pattern=_REGION)]


class VerifyFinished(_Message):
    type: Literal["verify.finished"] = "verify.finished"
    job_id: uuid.UUID
    role: Literal["plan", "apply"]
    ok: bool
    # A reason safe to show: never the external id, never a credential.
    reason: Annotated[str, Field(max_length=200)] | None = None


class PlanJob(_Message):
    """`terraform plan` (or `plan -destroy`) of one version against the partner's sandbox."""

    type: Literal["plan"] = "plan"
    job_id: uuid.UUID  # the deployment plan's id
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    action: Literal["apply", "destroy"]
    template: Annotated[str, Field(pattern=_TEMPLATE)]
    template_version: Annotated[str, Field(pattern=_SEMVER)]
    region: Annotated[str, Field(pattern=_REGION)]
    account_id: Annotated[str, Field(pattern=_ACCOUNT)]
    role_arn: Annotated[str, Field(pattern=_ROLE_ARN)]  # the read-only plan role
    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    variables: Variables = Field(max_length=20)


class PlanStarted(_Message):
    type: Literal["plan.started"] = "plan.started"
    job_id: uuid.UUID


class PlanCounts(_Message):
    add: Annotated[int, Field(ge=0)]
    change: Annotated[int, Field(ge=0)]
    destroy: Annotated[int, Field(ge=0)]


class PlanReady(_Message):
    type: Literal["plan.ready"] = "plan.ready"
    job_id: uuid.UUID
    plan_hash: Annotated[str, Field(pattern=_SHA256)]
    state_serial: Annotated[int, Field(ge=0)]
    counts: PlanCounts
    terraform_version: Annotated[str, Field(pattern=_SEMVER)]
    plan_file: StoredObject  # the saved `tfplan`
    plan_text: StoredObject  # `plan.txt`, scrubbed
    plan_json: StoredObject  # `plan.json`, scrubbed


class PlanFailed(_Message):
    type: Literal["plan.failed"] = "plan.failed"
    job_id: uuid.UUID
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]


class ApplyJob(_Message):
    """Run one approved, saved plan. Every field the worker re-checks is here."""

    type: Literal["apply"] = "apply"
    job_id: uuid.UUID  # the deployment's id
    plan_id: uuid.UUID
    partner_id: uuid.UUID
    project_id: uuid.UUID
    version_id: uuid.UUID
    version_number: Annotated[int, Field(ge=1)]
    action: Literal["apply", "destroy"]
    template: Annotated[str, Field(pattern=_TEMPLATE)]
    template_version: Annotated[str, Field(pattern=_SEMVER)]
    region: Annotated[str, Field(pattern=_REGION)]
    account_id: Annotated[str, Field(pattern=_ACCOUNT)]
    role_arn: Annotated[str, Field(pattern=_ROLE_ARN)]  # the apply role
    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    variables: Variables = Field(max_length=20)
    # The hash the approval names, and the state serial the plan was made against.
    approved_plan_hash: Annotated[str, Field(pattern=_SHA256)]
    state_serial: Annotated[int, Field(ge=0)]
    plan_file: StoredObject


class ApplyStarted(_Message):
    type: Literal["apply.started"] = "apply.started"
    job_id: uuid.UUID


class ApplyCounts(_Message):
    added: Annotated[int, Field(ge=0)]
    changed: Annotated[int, Field(ge=0)]
    destroyed: Annotated[int, Field(ge=0)]


class ApplySucceeded(_Message):
    type: Literal["apply.succeeded"] = "apply.succeeded"
    job_id: uuid.UUID
    counts: ApplyCounts
    # Non-secret outputs only: the worker drops every output Terraform marks sensitive.
    outputs: dict[str, Any]
    serial_after: Annotated[int, Field(ge=0)] | None = None
    log: StoredObject | None = None


class ApplyFailed(_Message):
    type: Literal["apply.failed"] = "apply.failed"
    job_id: uuid.UUID
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,49}$")]
    message: Annotated[str, Field(min_length=1, max_length=300)]
    log: StoredObject | None = None


Result = (
    GenerationStarted
    | GenerationSucceeded
    | GenerationFailed
    | ValidationStarted
    | ValidationFinished
    | ValidationFailed
    | PackageStarted
    | PackageSucceeded
    | PackageFailed
    | DiagramStarted
    | DiagramSucceeded
    | DiagramFailed
    | VerifyFinished
    | PlanStarted
    | PlanReady
    | PlanFailed
    | ApplyStarted
    | ApplySucceeded
    | ApplyFailed
)
GenerationResult = Annotated[Result, Field(discriminator="type")]
_RESULTS: TypeAdapter[GenerationResult] = TypeAdapter(GenerationResult)


def parse_result(body: str) -> Result:
    """Parse a results-queue message body. Raises `pydantic.ValidationError` if it is invalid."""
    return _RESULTS.validate_json(body)


def artifact_prefix(partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int) -> str:
    """The folder one version's artifacts live in. The partner id is always the first part."""
    return f"{partner_id}/{project_id}/v{version_number}/"


def base_package_key(partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int) -> str:
    """Where a version's base package (Terraform project, README, validation report) is stored.

    The key holds only identifiers. The file name a consultant sees is set when the download
    link is made.
    """
    return f"{artifact_prefix(partner_id, project_id, version_number)}packages/base.zip"


def diagram_keys(
    partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int
) -> tuple[str, str]:
    """Where a version's `.drawio` and SVG files are stored. Identifiers only."""
    prefix = f"{artifact_prefix(partner_id, project_id, version_number)}diagram/"
    return (
        f"{prefix}architecture-v{version_number}.drawio",
        f"{prefix}architecture-v{version_number}.svg",
    )
