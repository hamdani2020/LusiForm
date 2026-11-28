"""Idempotency store for write endpoints."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.data.models.base import SHA256_RE, Base, created_at_col, partner_fk, uuid_pk


class IdempotencyKey(Base):
    """One completed write, keyed by the caller's `Idempotency-Key` and the route.

    `request_hash` is the SHA-256 of the canonical request, so a retry with the same
    key but a different body can be told apart (422). `response_json` is the stored
    response to replay. Rows expire at `expires_at` and are purged by TTL cleanup.
    """

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("partner_id", "key", "route"),
        CheckConstraint("key <> ''", name="key_not_empty"),
        CheckConstraint(f"request_hash ~ '{SHA256_RE}'", name="request_hash_format"),
        Index("ix_idempotency_keys_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    partner_id: Mapped[uuid.UUID] = partner_fk()
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    route: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[dict[str, Any]] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=text("now() + interval '24 hours'")
    )


__all__ = ["IdempotencyKey"]
