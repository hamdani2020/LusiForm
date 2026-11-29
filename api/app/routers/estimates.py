"""Architecture graph and cost estimate endpoints for a project version."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.artifacts import ArtifactStore, ArtifactUnavailable, get_artifact_store, read_json
from app.context import RequestContext
from app.data.database import Database, TenantRepositories
from app.deps import get_database, get_request_context
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.estimate import records
from app.estimate.assumptions import Assumptions
from app.estimate.csv_export import build_csv
from app.estimate.pricing import (
    BotoPricingClient,
    MissingPrice,
    PriceService,
    PricingClient,
    PricingError,
)
from app.estimate.service import BASIS, EstimateError
from app.idempotency import run_idempotent
from app.routers.projects import IdempotencyKeyHeader

router = APIRouter(
    prefix="/api/projects/{project_id}/versions/{version_id}",
    dependencies=[Depends(get_request_context)],
)


@lru_cache
def get_pricing_client() -> PricingClient:
    return BotoPricingClient()


ArtifactsDep = Annotated[ArtifactStore, Depends(get_artifact_store)]
PricingDep = Annotated[PricingClient, Depends(get_pricing_client)]
DbDep = Annotated[Database, Depends(get_database)]
CtxDep = Annotated[RequestContext, Depends(get_request_context)]


class LineItemOut(BaseModel):
    service: str
    terraform_resource: str
    billing_unit: str
    unit_price_usd: str
    quantity: str
    monthly_usd: str
    price_stale: bool


class BudgetOut(BaseModel):
    ceiling_usd: str
    percent_used: str
    over_budget: bool


class EstimateOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    created_at: datetime
    region: str
    monthly_total_usd: str
    annual_total_usd: str
    price_snapshot_at: datetime
    price_snapshot_age_seconds: int
    stale_prices: int
    assumptions: dict[str, int]
    assumption_set_id: uuid.UUID
    items: list[LineItemOut]
    budget: BudgetOut | None
    basis: str


def estimate_out(estimate: Any, aset: Any, version: Any) -> EstimateOut:
    detail = estimate.line_items_json
    items = [LineItemOut(**{k: i[k] for k in LineItemOut.model_fields}) for i in detail["items"]]
    budget = records.budget_for(version, Decimal(estimate.monthly_total))
    return EstimateOut(
        id=estimate.id,
        version_id=estimate.project_version_id,
        created_at=estimate.created_at,
        region=detail["region"],
        monthly_total_usd=format(estimate.monthly_total, "f"),
        annual_total_usd=format(estimate.annual_total, "f"),
        price_snapshot_at=estimate.price_snapshot_at,
        price_snapshot_age_seconds=records.age_seconds(
            estimate.price_snapshot_at, datetime.now(UTC)
        ),
        stale_prices=sum(1 for i in items if i.price_stale),
        assumptions=dict(aset.values_json),
        assumption_set_id=aset.id,
        items=items,
        budget=None if budget is None else BudgetOut(**budget),
        basis=detail.get("basis", BASIS),
    )


def _problem(exc: Exception) -> HTTPException:
    """Map an estimate failure to a response whose text is safe to show."""
    if isinstance(exc, records.GraphNotReady):
        return HTTPException(status_code=409, detail="The architecture graph is not ready yet.")
    if isinstance(exc, MissingPrice):
        return HTTPException(
            status_code=503,
            detail=f"{exc} The AWS Pricing API could not be reached and no earlier price is saved.",
        )
    if isinstance(exc, PricingError):
        return HTTPException(
            status_code=503, detail="Prices could not be refreshed from the AWS Pricing API."
        )
    if isinstance(exc, ArtifactUnavailable):
        return HTTPException(status_code=503, detail="The architecture graph could not be read.")
    if isinstance(exc, EstimateError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


def _version(repos: TenantRepositories, project_id: uuid.UUID, version_id: uuid.UUID) -> Any:
    repos.projects.get(project_id)  # another partner's project is a 404 for every role
    return repos.project_versions.get_for_project(project_id, version_id)


def _need_consultant(ctx: RequestContext) -> None:
    if not ctx.has_role(Role.CONSULTANT):
        raise NotAuthorized


@router.get("/graph")
def get_graph(
    project_id: uuid.UUID, version_id: uuid.UUID, ctx: CtxDep, db: DbDep, store: ArtifactsDep
) -> dict[str, Any]:
    with db.tenant(ctx) as repos:
        version = _version(repos, project_id, version_id)
        try:
            row = repos.architecture_graphs.for_version(version.id)
        except NotFound:
            raise _problem(records.GraphNotReady()) from None
        try:
            return read_json(store, ctx.partner_id, row.graph_json_s3_key)
        except ArtifactUnavailable as exc:
            raise _problem(exc) from None


@router.get("/estimate")
def get_estimate(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
    pricing: PricingDep,
) -> EstimateOut:
    try:
        with db.tenant(ctx) as repos:
            version = _version(repos, project_id, version_id)
            prices = PriceService(repos.price_cache, pricing)
            estimate, aset = records.current_estimate(
                repos, store, prices, ctx.partner_id, version.id
            )
            return estimate_out(estimate, aset, version)
    except (
        records.GraphNotReady,
        MissingPrice,
        PricingError,
        ArtifactUnavailable,
        EstimateError,
    ) as exc:
        raise _problem(exc) from None


@router.put("/assumptions", status_code=200, response_model=EstimateOut)
def put_assumptions(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    body: Assumptions,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
    pricing: PricingDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> EstimateOut:
        version = _version(repos, project_id, version_id)
        _need_consultant(ctx)
        prices = PriceService(repos.price_cache, pricing)
        try:
            estimate, aset = records.edit_assumptions(
                repos, store, prices, ctx.partner_id, version.id, body
            )
        except (
            records.GraphNotReady,
            MissingPrice,
            PricingError,
            ArtifactUnavailable,
            EstimateError,
        ) as exc:
            raise _problem(exc) from None
        return estimate_out(estimate, aset, version)

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=200, execute=work)


@router.post("/estimate/refresh", status_code=200, response_model=EstimateOut)
def refresh_estimate(
    request: Request,
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
    pricing: PricingDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> JSONResponse:
    def work(repos: TenantRepositories) -> EstimateOut:
        version = _version(repos, project_id, version_id)
        _need_consultant(ctx)
        prices = PriceService(repos.price_cache, pricing)
        try:
            estimate, aset = records.refresh_prices(
                repos, store, prices, ctx.partner_id, version.id
            )
        except (
            records.GraphNotReady,
            MissingPrice,
            PricingError,
            ArtifactUnavailable,
            EstimateError,
        ) as exc:
            raise _problem(exc) from None
        return estimate_out(estimate, aset, version)

    return run_idempotent(request, ctx, db, idempotency_key, None, status_code=200, execute=work)


@router.get("/estimate.csv")
def export_csv(
    project_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: CtxDep,
    db: DbDep,
    store: ArtifactsDep,
    pricing: PricingDep,
) -> Response:
    try:
        with db.tenant(ctx) as repos:
            version = _version(repos, project_id, version_id)
            prices = PriceService(repos.price_cache, pricing)
            estimate, aset = records.current_estimate(
                repos, store, prices, ctx.partner_id, version.id
            )
            body = build_csv(
                version_label=f"v{version.number}",
                region=estimate.line_items_json["region"],
                snapshot_at=estimate.price_snapshot_at,
                assumptions=aset.values_json,
                items=estimate.line_items_json["items"],
                monthly_total=format(estimate.monthly_total, "f"),
                annual_total=format(estimate.annual_total, "f"),
            )
            number = version.number
    except (
        records.GraphNotReady,
        MissingPrice,
        PricingError,
        ArtifactUnavailable,
        EstimateError,
    ) as exc:
        raise _problem(exc) from None
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="estimate-v{number}.csv"'},
    )
