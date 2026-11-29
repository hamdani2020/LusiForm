"""Handoff: what the version contains, and download links for the package.

A download link is issued only after, in this order:

1. the caller's partner owns the project and version (anyone else gets 404);
2. the caller is a consultant (the PRD gives package downloads to the consultant role);
3. the export gate passes: the Terraform gate AND the diagram parity check. If either does not,
   the request is refused with 409 and no link is made. There is no parameter that skips this.

The link is a presigned S3 URL valid for five minutes. Each issued link appends an
`audit_events` row, written and committed before the link is created, so a link never exists
without its audit entry.

The base package is built by the worker. If the version passes the gate but has no base package
yet (the job is still running, or failed), the request queues one and answers 409 "being
prepared"; the page tries again.

Links are minted per request and are not replayed through the idempotency store: replaying an
old response would hand back a link that has expired or one that was never audited.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app import pipeline
from app.artifacts import PRESIGN_SECONDS, ArtifactStore, ArtifactUnavailable, get_artifact_store
from app.audit import record
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.estimate.csv_export import estimate_csv
from app.packages import (
    DIAGRAM_DRAWIO,
    DIAGRAM_SVG,
    PackageProblem,
    build_full_package,
    full_package_key,
)

router = APIRouter(
    prefix="/api/projects/{project_id}/versions/{version_id}",
    dependencies=[Depends(get_request_context)],
)

ArtifactsDep = Annotated[ArtifactStore, Depends(get_artifact_store)]
DbDep = Annotated[Database, Depends(get_database)]
CtxDep = Annotated[RequestContext, Depends(get_request_context)]

KIND_PACKAGE_FULL = "package_full"


def _version(repos: TenantRepositories, project_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    repos.projects.get(project_id)  # another partner's project is a 404 for every role
    return repos.project_versions.get_for_project(project_id, version_id)


def package_filename(
    project_id: uuid.UUID, version_number: int, estimate_number: int | None
) -> str:
    """Built from ids and numbers only. No project or customer name."""
    base = f"lusiform-{project_id}-v{version_number}"
    return f"{base}.zip" if estimate_number is None else f"{base}-e{estimate_number}.zip"


# -- download ----------------------------------------------------------------------------------


class DownloadIn(BaseModel):
    kind: Literal["base", "full"]
    # The estimate the consultant is viewing. Omitted: the version's latest estimate.
    estimate_id: uuid.UUID | None = None


class DownloadOut(BaseModel):
    kind: str
    url: str
    expires_in_seconds: int
    filename: str
    sha256: str
    # Which of the version's estimates a full package holds (1 is the first).
    estimate_number: int | None


@router.post("/downloads", status_code=201)
def issue_download(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    body: DownloadIn,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
) -> DownloadOut:
    # Step 1: checks and what to build, in one transaction.
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        if not ctx.has_role(Role.CONSULTANT):
            raise NotAuthorized
        allowed, reasons = pipeline.export_allowed(repos, version.id)
        if not allowed:
            raise HTTPException(
                status_code=409,
                detail="Export is blocked: " + "; ".join(reasons) + ".",
            )
        bases = repos.artifacts.list_for_version(version.id, pipeline.KIND_PACKAGE_BASE)
        if not bases:
            pipeline.maybe_enqueue_package(repos, version)  # a no-op while a job is in flight
        base = bases[-1] if bases else None
        plan: dict[str, Any] = {}
        if base is not None and body.kind == "full":
            estimate = (
                repos.estimates.get_for_version(version.id, body.estimate_id)
                if body.estimate_id is not None
                else repos.estimates.latest(version.id)
            )
            if estimate is None:
                raise HTTPException(
                    status_code=422,
                    detail="Create an estimate before downloading the full package.",
                )
            aset = repos.assumption_sets.get(estimate.assumption_set_id)
            diagram = repos.diagrams.latest_passed(version.id)
            prefix = base.s3_key.rsplit("packages/", 1)[0]
            target = full_package_key(prefix, estimate.id, None if diagram is None else diagram.id)
            cached = [
                a
                for a in repos.artifacts.list_for_version(version.id, KIND_PACKAGE_FULL)
                if a.s3_key == target
            ]
            plan = {
                "estimate_id": estimate.id,
                "estimate_number": repos.estimates.number_of(version.id, estimate.id),
                "csv": estimate_csv(version.number, estimate, aset),
                "diagram_id": None if diagram is None else diagram.id,
                "diagram_files": {
                    DIAGRAM_DRAWIO: None if diagram is None else diagram.drawio_s3_key,
                    DIAGRAM_SVG: None if diagram is None else diagram.svg_s3_key,
                },
                "target": target,
                "cached_sha": cached[-1].sha256 if cached else None,
            }
        number, project = version.number, project_id

    if base is None:
        # Nothing to download yet. (The queued job commits with the transaction above.)
        raise HTTPException(
            status_code=409, detail="The package is being prepared. Try again in a moment."
        )

    # Step 2: build the full package outside the transaction (it reads and writes S3).
    estimate_number: int | None = None
    key, sha = base.s3_key, base.sha256
    filename = package_filename(project, number, None)
    new_artifact = False
    if body.kind == "full":
        estimate_number = plan["estimate_number"]
        try:
            built = build_full_package(
                store,
                ctx.partner_id,
                base_key=base.s3_key,
                base_sha256=base.sha256,
                version_number=number,
                estimate_number=estimate_number or 1,
                estimate_csv=plan["csv"],
                diagram_files=plan["diagram_files"],
                target_key=plan["target"],
                existing_sha256=plan["cached_sha"],
            )
        except PackageProblem as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ArtifactUnavailable:
            raise HTTPException(
                status_code=503, detail="The package could not be built right now."
            ) from None
        key, sha = built.key, built.sha256
        new_artifact = plan["cached_sha"] is None or built.built
        filename = package_filename(project, number, estimate_number)

    # Step 3: audit, committed before the link exists.
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        if new_artifact:
            repos.artifacts.add_artifact(version.id, KIND_PACKAGE_FULL, key, sha)
        record(
            repos,
            "package.downloaded",
            "project_version",
            target_id=version.id,
            after={
                "kind": body.kind,
                "version_number": number,
                "sha256": sha,
                "estimate_number": estimate_number,
                "expires_in_seconds": PRESIGN_SECONDS,
            },
        )

    # Step 4: the link.
    try:
        url = store.presign(ctx.partner_id, key, filename=filename, expires_in=PRESIGN_SECONDS)
    except ArtifactUnavailable:
        raise HTTPException(
            status_code=503, detail="A download link could not be created right now."
        ) from None
    return DownloadOut(
        kind=body.kind,
        url=url,
        expires_in_seconds=PRESIGN_SECONDS,
        filename=filename,
        sha256=sha,
        estimate_number=estimate_number,
    )


# -- the Handoff summary --------------------------------------------------------------------------


class ContentItem(BaseModel):
    id: Literal["terraform_package", "validation_report", "estimate_csv", "diagram"]
    name: str
    format: str
    size_bytes: int | None
    available: bool
    # Why it is not available yet; null when it is.
    unavailable_reason: str | None


class GateSummary(BaseModel):
    # passed, failed, running (validation not finished) or none (never requested).
    state: str
    reasons: list[str]


class EstimateSummary(BaseModel):
    id: uuid.UUID
    number: int
    monthly_total_usd: str
    annual_total_usd: str
    price_snapshot_at: datetime


class HandoffOut(BaseModel):
    version_number: int
    gate: GateSummary
    # passed or pending. The diagram spec supplies the check; until then it reads pending.
    parity: str
    package_state: str  # ready, preparing, blocked
    estimate: EstimateSummary | None
    # The sandbox result, when a deployment exists. Null: none yet.
    sandbox: str | None
    contents: list[ContentItem]
    can_download: bool


@router.get("/handoff")
def get_handoff(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> HandoffOut:
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        state = pipeline.terraform_gate_for(repos, version.id)
        parity = pipeline.parity_passed(repos, version.id)
        allowed = state.gate.passed and parity
        bases = repos.artifacts.list_for_version(version.id, pipeline.KIND_PACKAGE_BASE)
        reports = repos.artifacts.list_for_version(version.id, pipeline.KIND_VALIDATION_REPORT)
        diagram = repos.diagrams.latest_passed(version.id)
        estimate = repos.estimates.latest(version.id)
        estimate_summary = None
        if estimate is not None:
            estimate_summary = EstimateSummary(
                id=estimate.id,
                number=repos.estimates.number_of(version.id, estimate.id),
                monthly_total_usd=format(estimate.monthly_total, "f"),
                annual_total_usd=format(estimate.annual_total, "f"),
                price_snapshot_at=estimate.price_snapshot_at,
            )
        number = version.number

    def size_of(key: str | None) -> int | None:
        if key is None:
            return None
        try:
            return store.size(ctx.partner_id, key)
        except (ArtifactUnavailable, NotFound):
            return None

    gate_state = (
        "passed"
        if state.gate.passed
        else "failed"
        if state.state in ("finished", "failed")
        else "running"
        if state.state in ("queued", "running")
        else "none"
    )
    reason = "Blocked until validation passes and the diagram parity check passes."
    package_ready = allowed and bool(bases)
    contents = [
        ContentItem(
            id="terraform_package",
            name="Terraform project",
            format="zip",
            size_bytes=size_of(bases[-1].s3_key) if bases else None,
            available=package_ready,
            unavailable_reason=None
            if package_ready
            else ("Being prepared." if allowed else reason),
        ),
        ContentItem(
            id="validation_report",
            name="Validation report",
            format="json",
            size_bytes=size_of(reports[-1].s3_key) if reports else None,
            available=bool(reports),
            unavailable_reason=None if reports else "Validation has not finished.",
        ),
        ContentItem(
            id="estimate_csv",
            name="Cost estimate",
            format="csv",
            size_bytes=None,
            available=estimate_summary is not None,
            unavailable_reason=None if estimate_summary else "No estimate has been created yet.",
        ),
        ContentItem(
            id="diagram",
            name="Architecture diagram",
            format="drawio",
            size_bytes=size_of(diagram.drawio_s3_key) if diagram else None,
            available=diagram is not None and bool(diagram.drawio_s3_key),
            unavailable_reason=None
            if diagram is not None
            else "The diagram has not been generated or has not passed its checks.",
        ),
    ]
    return HandoffOut(
        version_number=number,
        gate=GateSummary(state=gate_state, reasons=list(state.gate.reasons)),
        parity="passed" if parity else "pending",
        package_state="ready" if package_ready else "preparing" if allowed else "blocked",
        estimate=estimate_summary,
        sandbox=None,
        contents=contents,
        can_download=package_ready,
    )
