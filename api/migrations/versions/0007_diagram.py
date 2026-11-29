"""diagram: the `diagram` job kind and the diagram result columns

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30 09:00:00.000000

- `generation_jobs.kind` gains `diagram`.
- `diagram_artifacts` gains `diagram_job_id` (which job made the files; composite FK, so a job of
  another partner cannot be named), `mismatches_json` and `validation_problems_json` (what the
  diagram checks found), and `drawio_sha256` / `svg_sha256`.

The migration is data-free. Existing rows (none are written before this spec) read as pending
checks with no mismatches.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("generate", "validate", "package")
NEW_KINDS = (*OLD_KINDS, "diagram")
SHA256 = "^[0-9a-f]{64}$"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_generation_jobs_kind"), "generation_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_generation_jobs_kind"), "generation_jobs", _in("kind", NEW_KINDS)
    )

    op.add_column("diagram_artifacts", sa.Column("diagram_job_id", sa.UUID(), nullable=True))
    op.add_column(
        "diagram_artifacts",
        sa.Column(
            "mismatches_json",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "diagram_artifacts",
        sa.Column(
            "validation_problems_json",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("diagram_artifacts", sa.Column("drawio_sha256", sa.String(length=64)))
    op.add_column("diagram_artifacts", sa.Column("svg_sha256", sa.String(length=64)))
    op.create_check_constraint(
        op.f("ck_diagram_artifacts_drawio_sha256_format"),
        "diagram_artifacts",
        f"drawio_sha256 IS NULL OR drawio_sha256 ~ '{SHA256}'",
    )
    op.create_check_constraint(
        op.f("ck_diagram_artifacts_svg_sha256_format"),
        "diagram_artifacts",
        f"svg_sha256 IS NULL OR svg_sha256 ~ '{SHA256}'",
    )
    op.create_foreign_key(
        op.f("fk_diagram_artifacts_diagram_job_id_partner_id_generation_jobs"),
        "diagram_artifacts",
        "generation_jobs",
        ["diagram_job_id", "partner_id"],
        ["id", "partner_id"],
    )
    op.create_index(
        op.f("ix_diagram_artifacts_diagram_job_id"),
        "diagram_artifacts",
        ["diagram_job_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_diagram_artifacts_diagram_job_id"), table_name="diagram_artifacts")
    op.drop_constraint(
        op.f("fk_diagram_artifacts_diagram_job_id_partner_id_generation_jobs"),
        "diagram_artifacts",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_diagram_artifacts_svg_sha256_format"), "diagram_artifacts", type_="check"
    )
    op.drop_constraint(
        op.f("ck_diagram_artifacts_drawio_sha256_format"), "diagram_artifacts", type_="check"
    )
    for column in (
        "svg_sha256",
        "drawio_sha256",
        "validation_problems_json",
        "mismatches_json",
        "diagram_job_id",
    ):
        op.drop_column("diagram_artifacts", column)

    # A diagram job cannot exist under the old constraint, so remove them first.
    op.execute("DELETE FROM generation_jobs WHERE kind = 'diagram'")
    op.drop_constraint(op.f("ck_generation_jobs_kind"), "generation_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_generation_jobs_kind"), "generation_jobs", _in("kind", OLD_KINDS)
    )
