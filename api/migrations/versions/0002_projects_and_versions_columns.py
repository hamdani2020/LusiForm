"""projects: customer_name, region; project_versions: source_version_id

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-11 09:00:00.000000

`projects.updated_at` and `unique(project_id, number)` on `project_versions` already
exist from 0001, so they are not repeated here. Adding a column does not fire the
row-level immutability triggers on `project_versions`, which stay in place.
The migration is data-free: the columns are NOT NULL with no default, so it only
applies to a projects table with no rows (no project creation path exists before this).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("customer_name", sa.String(length=200), nullable=False))
    op.add_column("projects", sa.Column("region", sa.String(length=30), nullable=False))
    op.add_column("project_versions", sa.Column("source_version_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_project_versions_source_version_id_partner_id_project_versions"),
        "project_versions",
        "project_versions",
        ["source_version_id", "partner_id"],
        ["id", "partner_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_project_versions_source_version_id_partner_id_project_versions"),
        "project_versions",
        type_="foreignkey",
    )
    op.drop_column("project_versions", "source_version_id")
    op.drop_column("projects", "region")
    op.drop_column("projects", "customer_name")
