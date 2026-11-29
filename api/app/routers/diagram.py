"""The Diagram stage's endpoints: status and checks, the preview, and downloads.

Diagrams are produced only by the worker from the stored graph. There is no endpoint that accepts
diagram XML, a layout or a position, and none that edits a diagram or a check result.

- `GET .../diagram` is the state, validation and parity results with each mismatch.
- `GET .../diagram/preview.svg` serves the SVG for inline display. It is served by the API (not
  through a storage link), so the browser needs no cross-origin access to the bucket and no
  customer data goes to a third party. It is shown even when a check failed, so a mismatch can be
  looked at; it is not offered as a download then.
- `GET .../diagram.drawio` and `.svg` issue five-minute presigned links, only while both checks
  pass, only for consultants, each one audited.
"""

import hashlib
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.artifacts import PRESIGN_SECONDS, ArtifactStore, ArtifactUnavailable, get_artifact_store
from app.audit import record
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.diagram_service import (
    DiagramJobOut,
    DiagramNotReady,
    DiagramRef,
    DiagramResult,
    get_diagram_validation,
    request_diagram_in,
)
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.idempotency import run_idempotent
from app.routers.projects import IdempotencyKeyHeader

router = APIRouter(
    prefix="/api/projects/{project_id}/versions/{version_id}",
    dependencies=[Depends(get_request_context)],
)

ArtifactsDep = Annotated[ArtifactStore, Depends(get_artifact_store)]
DbDep = Annotated[Database, Depends(get_database)]
CtxDep = Annotated[RequestContext, Depends(get_request_context)]

# The SVG is drawn with presentation attributes only, so it needs no script, font or image source.
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


@router.post("/diagram", status_code=202)
def request_diagram(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    """The version's diagram job: the queued, running or succeeded one, or a new one after a
    failure. Takes no body."""

    def work(repos: TenantRepositories) -> DiagramJobOut:
        try:
            return request_diagram_in(
                repos, ctx, DiagramRef(project_id=project_id, version_id=version_id)
            )
        except DiagramNotReady:
            raise HTTPException(
                status_code=409, detail="The architecture graph is not ready yet."
            ) from None

    return run_idempotent(request, ctx, db, idempotency_key, None, status_code=202, execute=work)


@router.get("/diagram")
def get_diagram(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep
) -> DiagramResult:
    return get_diagram_validation(db, ctx, DiagramRef(project_id=project_id, version_id=version_id))


def _row(repos: TenantRepositories, project_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    repos.projects.get(project_id)
    version = repos.project_versions.get_for_project(project_id, version_id)
    row = repos.diagrams.latest(version.id)
    if row is None:
        raise NotFound
    return version, row


@router.get("/diagram/preview.svg")
def preview(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> Response:
    with db.tenant(ctx) as repos:
        _, row = _row(repos, project_id, version_id)
        key, sha = row.svg_s3_key, row.svg_sha256
    if not key:
        raise NotFound
    try:
        body = store.read(ctx.partner_id, key)
    except ArtifactUnavailable:
        raise HTTPException(status_code=503, detail="The preview could not be read.") from None
    if sha and hashlib.sha256(body).hexdigest() != sha:
        raise HTTPException(status_code=409, detail="The stored preview does not match its hash.")
    return Response(
        content=body,
        media_type="image/svg+xml",
        headers={
            "Content-Security-Policy": SVG_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


class DiagramDownload(BaseModel):
    format: Literal["drawio", "svg"]
    url: str
    expires_in_seconds: int
    filename: str
    sha256: str


def _download(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    fmt: Literal["drawio", "svg"],
    ctx: RequestContext,
    db: Database,
    store: ArtifactStore,
) -> DiagramDownload:
    with db.tenant(ctx) as repos:
        version = repos.project_versions.get_for_project(project_id, version_id)
        repos.projects.get(project_id)
        if not ctx.has_role(Role.CONSULTANT):
            raise NotAuthorized
        row = repos.diagrams.latest_passed(version.id)
        if row is None:
            raise HTTPException(
                status_code=409,
                detail="The diagram cannot be downloaded until its validation and parity checks "
                "have passed.",
            )
        key = row.drawio_s3_key if fmt == "drawio" else row.svg_s3_key
        sha = row.drawio_sha256 if fmt == "drawio" else row.svg_sha256
        number = version.number
        if not key or not sha:
            raise NotFound
        # Written and committed before the link exists.
        record(
            repos,
            "diagram.downloaded",
            "project_version",
            target_id=version.id,
            after={"format": fmt, "version_number": number, "sha256": sha},
        )
    filename = f"architecture-v{number}.{fmt}"
    try:
        url = store.presign(ctx.partner_id, key, filename=filename, expires_in=PRESIGN_SECONDS)
    except ArtifactUnavailable:
        raise HTTPException(
            status_code=503, detail="A download link could not be created right now."
        ) from None
    return DiagramDownload(
        format=fmt, url=url, expires_in_seconds=PRESIGN_SECONDS, filename=filename, sha256=sha
    )


@router.get("/diagram.drawio")
def download_drawio(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> DiagramDownload:
    return _download(project_id, version_id, "drawio", ctx, db, store)


@router.get("/diagram.svg")
def download_svg(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> DiagramDownload:
    return _download(project_id, version_id, "svg", ctx, db, store)
