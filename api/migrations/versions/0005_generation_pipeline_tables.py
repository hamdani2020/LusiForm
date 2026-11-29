"""generation pipeline: outbox, assumption_defaults, price_cache

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-16 09:00:00.000000

`outbox` holds job messages until they are published to SQS. `assumption_defaults` holds
default estimate assumptions (a NULL `partner_id` is the one platform row). `price_cache`
holds Pricing API prices and has no `partner_id`: prices are the same for every partner.

The platform default row is reference data, not tenant data, and the first estimate needs it.
Its values are placeholders until the AWS reviewer confirms them (design open question 2).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# PLACEHOLDER defaults: unreviewed. Keys are the assumption fields the estimate service reads.
PLATFORM_DEFAULT = {
    "requests_per_month": 1_000_000,
    "database_storage_gb": 20,
    "data_transfer_out_gb": 50,
    "runtime_hours_per_month": 730,
    "avg_log_bytes_per_request": 1024,
}


def upgrade() -> None:
    op.create_table(
        "outbox",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("queue", sa.String(length=50), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.String(length=200), nullable=True),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_outbox_attempts_non_negative")),
        sa.CheckConstraint("queue <> ''", name=op.f("ck_outbox_queue_not_empty")),
        sa.ForeignKeyConstraint(
            ["partner_id"], ["partners.id"], name=op.f("fk_outbox_partner_id_partners")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox")),
    )
    op.create_index(op.f("ix_outbox_partner_id"), "outbox", ["partner_id"], unique=False)
    op.create_index(
        "ix_outbox_unpublished",
        "outbox",
        ["created_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )

    op.create_table(
        "assumption_defaults",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("partner_id", sa.UUID(), nullable=True),
        sa.Column("values_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"],
            ["partners.id"],
            name=op.f("fk_assumption_defaults_partner_id_partners"),
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_assumption_defaults_updated_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assumption_defaults")),
    )
    op.create_index(
        "uq_assumption_defaults_platform",
        "assumption_defaults",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("partner_id IS NULL"),
    )
    op.create_index(
        "uq_assumption_defaults_partner",
        "assumption_defaults",
        ["partner_id"],
        unique=True,
        postgresql_where=sa.text("partner_id IS NOT NULL"),
    )
    op.execute(
        sa.text(
            "INSERT INTO assumption_defaults (partner_id, values_json) VALUES (NULL, :v)"
        ).bindparams(sa.bindparam("v", PLATFORM_DEFAULT, type_=postgresql.JSONB))
    )

    op.create_table(
        "price_cache",
        sa.Column("region", sa.String(length=30), nullable=False),
        sa.Column("service_code", sa.String(length=100), nullable=False),
        sa.Column("filter_hash", sa.String(length=64), nullable=False),
        sa.Column("unit_price_usd", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column("unit", sa.String(length=50), nullable=False),
        sa.Column("raw_sku", sa.Text(), nullable=True),
        sa.Column("fetched_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "region <> '' AND service_code <> ''", name=op.f("ck_price_cache_keys_not_empty")
        ),
        sa.CheckConstraint(
            "filter_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_price_cache_filter_hash_format")
        ),
        sa.CheckConstraint("unit_price_usd >= 0", name=op.f("ck_price_cache_price_non_negative")),
        sa.PrimaryKeyConstraint("region", "service_code", "filter_hash", name="pk_price_cache"),
    )


def downgrade() -> None:
    op.drop_table("price_cache")
    op.drop_index("uq_assumption_defaults_partner", table_name="assumption_defaults")
    op.drop_index("uq_assumption_defaults_platform", table_name="assumption_defaults")
    op.drop_table("assumption_defaults")
    op.drop_index("ix_outbox_unpublished", table_name="outbox")
    op.drop_index(op.f("ix_outbox_partner_id"), table_name="outbox")
    op.drop_table("outbox")
