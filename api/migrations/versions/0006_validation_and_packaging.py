"""validation and packaging: job kinds, validation run status, validation_findings

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-23 09:00:00.000000

- `generation_jobs.kind` (generate, validate, package): all pipeline work shares one job table.
  Existing rows are generation jobs, so the column defaults to `generate`.
- `validation_runs.status` (passed, failed, errored) and `validation_job_id`. Rows written before
  this migration read as `errored`, so the Terraform gate fails closed on them.
- `validation_findings`: append-only, with the same update, delete and truncate guards as
  `validation_runs`.

The migration is data-free.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_KINDS = ("generate", "validate", "package")
RUN_STATUSES = ("passed", "failed", "errored")
SEVERITIES = ("HIGH", "MEDIUM", "LOW")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column(
        "generation_jobs",
        sa.Column("kind", sa.String(length=20), server_default="generate", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_generation_jobs_kind"), "generation_jobs", _in("kind", JOB_KINDS)
    )
    op.create_unique_constraint(
        op.f("uq_generation_jobs_id_partner_id"), "generation_jobs", ["id", "partner_id"]
    )

    op.add_column(
        "validation_runs",
        sa.Column("status", sa.String(length=20), server_default="errored", nullable=False),
    )
    op.add_column("validation_runs", sa.Column("validation_job_id", sa.UUID(), nullable=True))
    op.create_check_constraint(
        op.f("ck_validation_runs_status"), "validation_runs", _in("status", RUN_STATUSES)
    )
    op.create_unique_constraint(
        op.f("uq_validation_runs_id_partner_id"), "validation_runs", ["id", "partner_id"]
    )
    op.create_foreign_key(
        op.f("fk_validation_runs_validation_job_id_partner_id_generation_jobs"),
        "validation_runs",
        "generation_jobs",
        ["validation_job_id", "partner_id"],
        ["id", "partner_id"],
    )
    op.create_index(
        op.f("ix_validation_runs_validation_job_id"),
        "validation_runs",
        ["validation_job_id"],
        unique=False,
    )

    op.create_table(
        "validation_findings",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("project_version_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("tool", sa.String(length=50), nullable=False),
        sa.Column("rule_id", sa.String(length=100), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("file", sa.String(length=500), nullable=True),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in("severity", SEVERITIES), name=op.f("ck_validation_findings_severity")
        ),
        sa.CheckConstraint(
            "tool <> '' AND rule_id <> ''",
            name=op.f("ck_validation_findings_tool_and_rule_not_empty"),
        ),
        sa.CheckConstraint(
            "line IS NULL OR line >= 1", name=op.f("ck_validation_findings_line_positive")
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"], ["partners.id"], name=op.f("fk_validation_findings_partner_id_partners")
        ),
        sa.ForeignKeyConstraint(
            ["project_version_id", "partner_id"],
            ["project_versions.id", "project_versions.partner_id"],
            name=op.f("fk_validation_findings_project_version_id_partner_id_project_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "partner_id"],
            ["validation_runs.id", "validation_runs.partner_id"],
            name=op.f("fk_validation_findings_run_id_partner_id_validation_runs"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_validation_findings")),
    )
    op.create_index(
        op.f("ix_validation_findings_partner_id"),
        "validation_findings",
        ["partner_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_validation_findings_project_version_id"),
        "validation_findings",
        ["project_version_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_validation_findings_run_id"), "validation_findings", ["run_id"], unique=False
    )
    op.execute(
        "CREATE TRIGGER validation_findings_no_mutation BEFORE UPDATE OR DELETE "
        "ON validation_findings FOR EACH ROW EXECUTE FUNCTION lusiform_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER validation_findings_no_truncate BEFORE TRUNCATE "
        "ON validation_findings FOR EACH STATEMENT EXECUTE FUNCTION lusiform_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER validation_findings_no_truncate ON validation_findings")
    op.execute("DROP TRIGGER validation_findings_no_mutation ON validation_findings")
    op.drop_index(op.f("ix_validation_findings_run_id"), table_name="validation_findings")
    op.drop_index(
        op.f("ix_validation_findings_project_version_id"), table_name="validation_findings"
    )
    op.drop_index(op.f("ix_validation_findings_partner_id"), table_name="validation_findings")
    op.drop_table("validation_findings")

    op.drop_index(op.f("ix_validation_runs_validation_job_id"), table_name="validation_runs")
    op.drop_constraint(
        op.f("fk_validation_runs_validation_job_id_partner_id_generation_jobs"),
        "validation_runs",
        type_="foreignkey",
    )
    op.drop_constraint(op.f("uq_validation_runs_id_partner_id"), "validation_runs", type_="unique")
    op.drop_constraint(op.f("ck_validation_runs_status"), "validation_runs", type_="check")
    op.drop_column("validation_runs", "validation_job_id")
    op.drop_column("validation_runs", "status")

    op.drop_constraint(op.f("uq_generation_jobs_id_partner_id"), "generation_jobs", type_="unique")
    op.drop_constraint(op.f("ck_generation_jobs_kind"), "generation_jobs", type_="check")
    op.drop_column("generation_jobs", "kind")
