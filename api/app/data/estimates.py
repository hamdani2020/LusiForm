"""Repositories for estimates: assumption sets, estimates, assumption defaults, the price cache.

`AssumptionSetRepository` and `EstimateRepository` are tenant repositories and insert only: an
edit never changes a row, it adds a new assumption set and a new estimate for the same version.

`AssumptionDefaultsRepository` and `PriceCacheRepository` read platform-global rows (the
platform default assumptions and Pricing API prices are the same for every partner), the way
`TemplateCatalogRepository` reads template versions. The defaults repository still looks up the
caller's own partner row first and never returns another partner's.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.context import RequestContext
from app.data.base import IdRepository
from app.data.models import AssumptionDefault, AssumptionSet, Estimate, PriceCacheEntry
from app.errors import NotFound


class AssumptionSetRepository(IdRepository[AssumptionSet]):
    """Insert only. Each edit is a new row; the newest row is the current one."""

    model = AssumptionSet

    def add_set(self, version_id: uuid.UUID, values: dict[str, Any]) -> AssumptionSet:
        return self._add(
            project_version_id=version_id, values_json=values, created_by=self._ctx.user_id
        )

    def latest(self, version_id: uuid.UUID) -> AssumptionSet | None:
        stmt = (
            self._scoped()
            .where(AssumptionSet.project_version_id == version_id)
            .order_by(AssumptionSet.created_at.desc(), AssumptionSet.id.desc())
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def count_for_version(self, version_id: uuid.UUID) -> int:
        stmt = self._scoped().where(AssumptionSet.project_version_id == version_id)
        return len(list(self._session.execute(stmt).scalars()))


class EstimateRepository(IdRepository[Estimate]):
    """Insert only: an estimate is immutable."""

    model = Estimate

    def add_estimate(
        self,
        version_id: uuid.UUID,
        assumption_set_id: uuid.UUID,
        *,
        price_snapshot_at: datetime,
        monthly_total: Decimal,
        annual_total: Decimal,
        line_items: dict[str, Any],
    ) -> Estimate:
        return self._add(
            project_version_id=version_id,
            assumption_set_id=assumption_set_id,
            price_snapshot_at=price_snapshot_at,
            monthly_total=monthly_total,
            annual_total=annual_total,
            line_items_json=line_items,
        )

    def latest(self, version_id: uuid.UUID) -> Estimate | None:
        stmt = (
            self._scoped()
            .where(Estimate.project_version_id == version_id)
            .order_by(Estimate.created_at.desc(), Estimate.id.desc())
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def count_for_version(self, version_id: uuid.UUID) -> int:
        stmt = self._scoped().where(Estimate.project_version_id == version_id)
        return len(list(self._session.execute(stmt).scalars()))

    def get_for_version(self, version_id: uuid.UUID, estimate_id: uuid.UUID) -> Estimate:
        """One of the version's own estimates. Another version's estimate is `NotFound`."""
        row = self._session.execute(
            self._scoped().where(
                Estimate.id == estimate_id, Estimate.project_version_id == version_id
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFound
        return row

    def number_of(self, version_id: uuid.UUID, estimate_id: uuid.UUID) -> int:
        """1 for the version's first estimate, 2 for the next, and so on (oldest first)."""
        ids = self._session.execute(
            select(Estimate.id)
            .where(
                Estimate.partner_id == self._ctx.partner_id,
                Estimate.project_version_id == version_id,
            )
            .order_by(Estimate.created_at, Estimate.id)
        ).scalars()
        for number, found in enumerate(ids, start=1):
            if found == estimate_id:
                return number
        raise NotFound


class AssumptionDefaultsRepository:
    """The default assumptions for the caller: the partner's own row, else the platform row."""

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self._ctx = ctx
        self._session = session

    def resolve(self) -> dict[str, Any]:
        own = self._session.execute(
            select(AssumptionDefault).where(AssumptionDefault.partner_id == self._ctx.partner_id)
        ).scalar_one_or_none()
        if own is not None:
            return dict(own.values_json)
        platform = self._session.execute(
            select(AssumptionDefault).where(AssumptionDefault.partner_id.is_(None))
        ).scalar_one_or_none()
        if platform is None:
            raise NotFound  # the migration seeds one; its absence is a deployment fault
        return dict(platform.values_json)


class PriceCacheRepository:
    """Cached Pricing API prices. Platform-global: no `partner_id`, the same for everyone."""

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self._ctx = ctx
        self._session = session

    def get(self, region: str, service_code: str, filter_hash: str) -> PriceCacheEntry | None:
        return self._session.get(PriceCacheEntry, (region, service_code, filter_hash))

    def put(
        self,
        region: str,
        service_code: str,
        filter_hash: str,
        *,
        unit_price_usd: Decimal,
        unit: str,
        raw_sku: str | None,
        fetched_at: datetime,
    ) -> None:
        stmt = pg_insert(PriceCacheEntry).values(
            region=region,
            service_code=service_code,
            filter_hash=filter_hash,
            unit_price_usd=unit_price_usd,
            unit=unit,
            raw_sku=raw_sku,
            fetched_at=fetched_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["region", "service_code", "filter_hash"],
            set_={
                "unit_price_usd": stmt.excluded.unit_price_usd,
                "unit": stmt.excluded.unit,
                "raw_sku": stmt.excluded.raw_sku,
                "fetched_at": stmt.excluded.fetched_at,
            },
        )
        self._session.execute(stmt)
        # Readers in this session must see the new row, not a stale identity-map copy.
        self._session.expire_all()
