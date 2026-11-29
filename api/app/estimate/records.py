"""Estimates through the repository layer: first assumption set, edit, refresh, read.

Rules (requirements 5 and 6):

- A version's first assumption set copies the partner's default assumptions, else the platform
  default (5.7).
- An assumption edit inserts a new assumption set and a new estimate for the same version. It
  never touches the graph, the artifacts or the generation job, so the version's Terraform output
  is unchanged (5.5).
- "Refresh prices" inserts a new estimate with the same assumption set and fresh prices (6.4).
- Reading the current estimate computes the first one if the version has none yet.

Nothing here logs or audits a free-text value. Audit rows name the version and the changed
assumption names.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.artifacts import ArtifactStore, read_json
from app.audit import record
from app.data.database import TenantRepositories
from app.errors import NotFound
from app.estimate.assumptions import Assumptions
from app.estimate.pricing import PriceService
from app.estimate.service import EstimateResult, budget_use, compute_estimate


class GraphNotReady(Exception):  # noqa: N818 - domain name
    """The version has no stored architecture graph yet (generation has not finished)."""


def load_graph(
    repos: TenantRepositories, store: ArtifactStore, partner_id: uuid.UUID, version_id: uuid.UUID
) -> dict[str, Any]:
    try:
        row = repos.architecture_graphs.for_version(version_id)
    except NotFound:
        raise GraphNotReady from None
    return read_json(store, partner_id, row.graph_json_s3_key)


def ensure_assumption_set(repos: TenantRepositories, version_id: uuid.UUID) -> Any:
    existing = repos.assumption_sets.latest(version_id)
    if existing is not None:
        return existing
    defaults = Assumptions.model_validate(repos.assumption_defaults.resolve())
    return repos.assumption_sets.add_set(version_id, defaults.as_dict())


def _store(
    repos: TenantRepositories,
    version_id: uuid.UUID,
    assumption_set_id: uuid.UUID,
    r: EstimateResult,
) -> Any:
    return repos.estimates.add_estimate(
        version_id,
        assumption_set_id,
        price_snapshot_at=r.price_snapshot_at,
        monthly_total=r.monthly_total,
        annual_total=r.annual_total,
        line_items=r.as_json(),
    )


def current_estimate(
    repos: TenantRepositories,
    store: ArtifactStore,
    prices: PriceService,
    partner_id: uuid.UUID,
    version_id: uuid.UUID,
) -> tuple[Any, Any]:
    """The latest estimate and its assumption set; computed now if the version has none."""
    estimate = repos.estimates.latest(version_id)
    if estimate is not None:
        return estimate, repos.assumption_sets.get(estimate.assumption_set_id)
    graph = load_graph(repos, store, partner_id, version_id)
    aset = ensure_assumption_set(repos, version_id)
    result = compute_estimate(graph, Assumptions.model_validate(aset.values_json), prices)
    estimate = _store(repos, version_id, aset.id, result)
    record(
        repos,
        "estimate.created",
        "estimate",
        target_id=estimate.id,
        after={"version_id": str(version_id), "reason": "first"},
    )
    return estimate, aset


def edit_assumptions(
    repos: TenantRepositories,
    store: ArtifactStore,
    prices: PriceService,
    partner_id: uuid.UUID,
    version_id: uuid.UUID,
    new: Assumptions,
) -> tuple[Any, Any]:
    graph = load_graph(repos, store, partner_id, version_id)
    previous = ensure_assumption_set(repos, version_id)
    result = compute_estimate(graph, new, prices)  # may raise MissingPrice: nothing is stored
    aset = repos.assumption_sets.add_set(version_id, new.as_dict())
    estimate = _store(repos, version_id, aset.id, result)
    changed = sorted(k for k, v in new.as_dict().items() if previous.values_json.get(k) != v)
    record(
        repos,
        "estimate.assumptions_changed",
        "estimate",
        target_id=estimate.id,
        after={"version_id": str(version_id), "changed": changed},
    )
    return estimate, aset


def refresh_prices(
    repos: TenantRepositories,
    store: ArtifactStore,
    prices: PriceService,
    partner_id: uuid.UUID,
    version_id: uuid.UUID,
) -> tuple[Any, Any]:
    graph = load_graph(repos, store, partner_id, version_id)
    aset = ensure_assumption_set(repos, version_id)
    result = compute_estimate(
        graph, Assumptions.model_validate(aset.values_json), prices, refresh=True
    )
    estimate = _store(repos, version_id, aset.id, result)
    record(
        repos,
        "estimate.prices_refreshed",
        "estimate",
        target_id=estimate.id,
        after={"version_id": str(version_id)},
    )
    return estimate, aset


def budget_for(version: Any, monthly_total: Decimal) -> dict[str, Any] | None:
    ceiling = version.intake_json.get("budget_ceiling_usd")
    if ceiling is None or Decimal(str(ceiling)) <= 0:
        return None
    return budget_use(monthly_total, Decimal(str(ceiling)))


def age_seconds(snapshot: datetime, now: datetime) -> int:
    return max(0, int((now - snapshot).total_seconds()))
