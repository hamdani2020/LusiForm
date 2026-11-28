"""intake_drafts: updated_by, dismissed_suggestions

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-12 09:00:00.000000

`updated_at` already exists from 0001. `updated_by` is nullable (drafts saved before
this column existed have no recorded author) and uses the composite tenant foreign key,
so it can only name a user of the same partner. `dismissed_suggestions` holds the ids of
suggestions the consultant dismissed, for example "network.az_count".
The migration is data-free.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_NAME = "fk_intake_drafts_updated_by_partner_id_users"


def upgrade() -> None:
    op.add_column("intake_drafts", sa.Column("updated_by", sa.UUID(), nullable=True))
    op.add_column(
        "intake_drafts",
        sa.Column(
            "dismissed_suggestions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        op.f(FK_NAME),
        "intake_drafts",
        "users",
        ["updated_by", "partner_id"],
        ["id", "partner_id"],
    )


def downgrade() -> None:
    op.drop_constraint(op.f(FK_NAME), "intake_drafts", type_="foreignkey")
    op.drop_column("intake_drafts", "dismissed_suggestions")
    op.drop_column("intake_drafts", "updated_by")
