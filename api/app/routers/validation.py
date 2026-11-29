"""The Terraform stage's read endpoints: the file tree and file content, and validation results.

Everything here is read-only. There is no endpoint that writes a generated file (a version's files
change only by cutting a new version), and none that changes a validation result or the gate.

Files are served only by exact match against the version's manifest. The path comes from the query
string and is compared to the manifest's list; it is never joined onto a directory or used as a
storage key by itself, so `..`, absolute paths and encoded variants simply do not match and answer
404, the same as a file that does not exist.
"""

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from lusiform_common.messages import artifact_prefix
from lusiform_common.validation import TOOLS, ValidationReport
from pydantic import BaseModel, ValidationError

from app import pipeline
from app.artifacts import ArtifactStore, ArtifactUnavailable, get_artifact_store
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.errors import NotFound

router = APIRouter(
    prefix="/api/projects/{project_id}/versions/{version_id}",
    dependencies=[Depends(get_request_context)],
)

ArtifactsDep = Annotated[ArtifactStore, Depends(get_artifact_store)]
DbDep = Annotated[Database, Depends(get_database)]
CtxDep = Annotated[RequestContext, Depends(get_request_context)]

MAX_CONTENT_BYTES = 1_000_000
_REQUIRED_VERSION = re.compile(r'required_version\s*=\s*"([^"\n]{1,40})"')
_PROVIDER_VERSION = re.compile(
    r'source\s*=\s*"hashicorp/aws"\s*version\s*=\s*"([^"\n]{1,40})"', re.DOTALL
)


def _version(repos: TenantRepositories, project_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    repos.projects.get(project_id)  # another partner's project is a 404 for every role
    return repos.project_versions.get_for_project(project_id, version_id)


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail="The stored files could not be read.")


# -- files -----------------------------------------------------------------------------------


class FileOut(BaseModel):
    path: str
    sha256: str


class FilesOut(BaseModel):
    template: str
    template_version: str
    manifest_sha256: str
    # From the generated main.tf; null if it cannot be read.
    terraform_constraint: str | None
    aws_provider_constraint: str | None
    files: list[FileOut]


class FileContentOut(BaseModel):
    path: str
    sha256: str
    line_count: int
    content: str


def _manifest(
    repos: TenantRepositories, ctx: RequestContext, store: ArtifactStore, version: Any
) -> tuple[dict[str, Any], str, str]:
    """The version's manifest (parsed), its hash, and the artifact prefix. 404 if not generated."""
    artifacts = repos.artifacts.list_for_version(version.id, pipeline.KIND_MANIFEST)
    if not artifacts:
        raise NotFound
    artifact = artifacts[-1]
    try:
        body = store.read(ctx.partner_id, artifact.s3_key)
    except ArtifactUnavailable:
        raise _unavailable() from None
    if hashlib.sha256(body).hexdigest() != artifact.sha256:
        raise HTTPException(status_code=409, detail="The stored manifest does not match its hash.")
    try:
        manifest = json.loads(body)
        files = manifest["files"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=409, detail="The stored manifest is not valid.") from None
    if not isinstance(files, dict):
        raise HTTPException(status_code=409, detail="The stored manifest is not valid.")
    prefix = artifact_prefix(ctx.partner_id, version.project_id, version.number)
    return manifest, artifact.sha256, prefix


def _read_file(
    ctx: RequestContext, store: ArtifactStore, prefix: str, path: str, expected: str
) -> bytes:
    try:
        content = store.read(ctx.partner_id, f"{prefix}terraform/{path}")
    except ArtifactUnavailable:
        raise _unavailable() from None
    if hashlib.sha256(content).hexdigest() != expected:
        raise HTTPException(
            status_code=409, detail="A stored file does not match the manifest. Regenerate."
        )
    return content


@router.get("/files")
def list_files(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> FilesOut:
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        manifest, manifest_sha, prefix = _manifest(repos, ctx, store, version)
        listed: dict[str, str] = manifest["files"]

    constraint: str | None = None
    provider: str | None = None
    if "main.tf" in listed:
        text = _read_file(ctx, store, prefix, "main.tf", listed["main.tf"]).decode(
            "utf-8", errors="replace"
        )
        found = _REQUIRED_VERSION.search(text)
        constraint = found.group(1) if found else None
        found = _PROVIDER_VERSION.search(text)
        provider = found.group(1) if found else None
    return FilesOut(
        template=str(manifest.get("template", "")),
        template_version=str(manifest.get("template_version", "")),
        manifest_sha256=manifest_sha,
        terraform_constraint=constraint,
        aws_provider_constraint=provider,
        files=[FileOut(path=p, sha256=h) for p, h in sorted(listed.items())],
    )


@router.get("/files/content")
def file_content(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
    path: Annotated[str, Query(min_length=1, max_length=500)],
) -> FileContentOut:
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        manifest, _, prefix = _manifest(repos, ctx, store, version)
        listed: dict[str, str] = manifest["files"]
    # An exact match against the manifest, or 404. Nothing else is ever looked up.
    expected = listed.get(path)
    if expected is None:
        raise NotFound
    content = _read_file(ctx, store, prefix, path, expected)
    if len(content) > MAX_CONTENT_BYTES:
        raise HTTPException(status_code=413, detail="This file is too large to show here.")
    text = content.decode("utf-8", errors="replace")
    return FileContentOut(
        path=path, sha256=expected, line_count=len(text.splitlines()), content=text
    )


# -- validation ------------------------------------------------------------------------------


class SeverityTotals(BaseModel):
    HIGH: int
    MEDIUM: int
    LOW: int


class ToolOut(BaseModel):
    tool: str
    tool_version: str
    status: str  # passed, failed or errored
    exit_code: int
    severity_counts: SeverityTotals
    summary: str


class GateOut(BaseModel):
    passed: bool
    reasons: list[str]


class ValidationOut(BaseModel):
    # none (never requested), queued, running, failed (could not run) or finished.
    state: str
    job_id: uuid.UUID | None
    error: str | None
    gate: GateOut
    parity_passed: bool
    export_allowed: bool
    tools: list[ToolOut]
    totals: SeverityTotals
    report_available: bool
    finished_at: datetime | None


class FindingOut(BaseModel):
    id: uuid.UUID
    tool: str
    rule_id: str
    severity: str
    message: str
    file: str | None
    line: int | None


class FindingsOut(BaseModel):
    total: int
    items: list[FindingOut]


@router.get("/validation")
def get_validation(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep
) -> ValidationOut:
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        state = pipeline.terraform_gate_for(repos, version.id)
        parity = pipeline.parity_passed(repos, version.id)
        reasons = list(state.gate.reasons)
        if not parity:
            reasons.append("the diagram parity check has not passed")
        job = None if state.job_id is None else repos.generation_jobs.get(state.job_id)
        report = repos.artifacts.list_for_version(version.id, pipeline.KIND_VALIDATION_REPORT)
        tools = [
            ToolOut(
                tool=r.tool,
                tool_version=r.tool_version,
                status=r.status,
                exit_code=r.exit_code,
                severity_counts=SeverityTotals(**r.severity_counts.model_dump()),
                summary=r.summary,
            )
            for r in state.results
        ]
        totals = SeverityTotals(
            HIGH=sum(t.severity_counts.HIGH for t in tools),
            MEDIUM=sum(t.severity_counts.MEDIUM for t in tools),
            LOW=sum(t.severity_counts.LOW for t in tools),
        )
        return ValidationOut(
            state=state.state,
            job_id=state.job_id,
            error=state.error,
            gate=GateOut(passed=state.gate.passed, reasons=list(state.gate.reasons)),
            parity_passed=parity,
            export_allowed=state.gate.passed and parity,
            tools=sorted(tools, key=lambda t: TOOLS.index(t.tool)),
            totals=totals,
            report_available=state.state == "finished" and bool(report),
            finished_at=None if job is None else job.finished_at,
        )


@router.get("/validation/findings")
def get_findings(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    severity: Annotated[str | None, Query(pattern="^(HIGH|MEDIUM|LOW)$")] = None,
    tool: Annotated[
        str | None, Query(pattern="^(terraform_fmt|terraform_validate|tflint|checkov)$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> FindingsOut:
    """The current validation's findings, most severe first. Empty until validation finishes."""
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        job_id = repos.validation_runs.latest_job_id(version.id)
        if job_id is None:
            return FindingsOut(total=0, items=[])
        runs = repos.validation_runs.for_job(version.id, job_id)
        rows, total = repos.validation_findings.list_for_runs(
            version.id,
            [r.id for r in runs],
            tool=tool,
            severity=severity,
            limit=limit,
            offset=offset,
        )
        return FindingsOut(
            total=total,
            items=[
                FindingOut(
                    id=f.id,
                    tool=f.tool,
                    rule_id=f.rule_id,
                    severity=f.severity,
                    message=f.message,
                    file=f.file,
                    line=f.line,
                )
                for f in rows
            ],
        )


@router.get("/validation/report")
def get_report(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> Response:
    """The validation report (JSON) of the current validation, as a download."""
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        reports = repos.artifacts.list_for_version(version.id, pipeline.KIND_VALIDATION_REPORT)
        if not reports:
            raise NotFound
        report = reports[-1]
        number = version.number
    try:
        body = store.read(ctx.partner_id, report.s3_key)
    except ArtifactUnavailable:
        raise _unavailable() from None
    if hashlib.sha256(body).hexdigest() != report.sha256:
        raise HTTPException(status_code=409, detail="The stored report does not match its hash.")
    try:
        ValidationReport.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status_code=409, detail="The stored report is not valid.") from None
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="validation-report-v{number}.json"',
            "Cache-Control": "no-store",
        },
    )
