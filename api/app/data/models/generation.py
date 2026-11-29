"""Generation pipeline tables: the job outbox, assumption defaults and the price cache."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.data.models.base import (
    SHA256_RE,
    Base,
    created_at_col,
    partner_fk,
    updated_at_col,
    uuid_pk,
)


class OutboxMessage(Base):
    """A message waiting to be published to a queue (transactional outbox).

    Written in the same transaction as the row it announces, so a crash between commit and
    publish never loses a job. The publisher sets `published_at` after the queue accepts it.
    The payload carries identifiers and parameter values only: no notes, no secrets.
    """

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint("queue <> ''", name="queue_not_empty"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        # The publisher's scan: unpublished rows, oldest first.
        Index(
            "ix_outbox_unpublished",
            "created_at",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    partner_id: Mapped[uuid.UUID] = partner_fk()
    queue: Mapped[str] = mapped_column(String(50), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    published_at: Mapped[datetime | None] = mapped_column(nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # A short machine-readable reason for the last failed publish. Never a payload value.
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)


class AssumptionDefault(Base):
    """Default estimate assumptions. `partner_id` NULL is the single platform default.

    A version's first assumption set copies the partner's row, else the platform row.
    Editing is in the agent-and-admin spec; this spec only reads.
    """

    __tablename__ = "assumption_defaults"
    __table_args__ = (
        # Postgres treats NULLs as distinct, so the platform row needs its own guard.
        Index(
            "uq_assumption_defaults_platform",
            text("(true)"),
            unique=True,
            postgresql_where=text("partner_id IS NULL"),
        ),
        Index(
            "uq_assumption_defaults_partner",
            "partner_id",
            unique=True,
            postgresql_where=text("partner_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"), nullable=True)
    values_json: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = updated_at_col()


class PriceCacheEntry(Base):
    """A cached AWS Pricing API price. Platform-global: prices are the same for every partner.

    One row per (region, service code, filter hash). `fetched_at` drives the 24-hour TTL.
    """

    __tablename__ = "price_cache"
    __table_args__ = (
        PrimaryKeyConstraint("region", "service_code", "filter_hash", name="pk_price_cache"),
        CheckConstraint("region <> '' AND service_code <> ''", name="keys_not_empty"),
        CheckConstraint(f"filter_hash ~ '{SHA256_RE}'", name="filter_hash_format"),
        CheckConstraint("unit_price_usd >= 0", name="price_non_negative"),
    )

    region: Mapped[str] = mapped_column(String(30), nullable=False)
    service_code: Mapped[str] = mapped_column(String(100), nullable=False)
    # SHA-256 of the canonical Pricing API filter set for the item.
    filter_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    unit_price_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    unit: Mapped[str] = mapped_column(String(50), nullable=False)
    raw_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(nullable=False)


__all__ = ["AssumptionDefault", "OutboxMessage", "PriceCacheEntry"]
