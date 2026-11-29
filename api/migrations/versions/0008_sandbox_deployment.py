"""sandbox deployment: onboarding columns, plan results, approval policy, live-resource reports

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-01 09:00:00.000000

- `sandbox_accounts`: the sandbox has two roles in the partner's account, a read-only **plan**
  role and an **apply** role (`role_arn` is the apply role). Each is verified on its own.
  Adds the region, a display name, the plan role, per-role status, `verified_at`, the template
  version the partner's policy was generated for, and a safe failure reason.
- `deployment_plans`: a plan row exists from the moment it is requested (`queued`), so the hash,
  output keys and state serial become nullable until the plan worker reports. The guard trigger is
  replaced: identity never changes; the result fields may be written once, when the plan goes
  `queued -> ready`; status moves forward only. New: `plan_file_s3_key`, `plan_json_s3_key`,
  `counts_json`, `terraform_version`, `created_by`, `error`, and `stale_serial` (the serial the
  sandbox was found at when the plan went stale).
- `deployments`: one per plan (unique `plan_id`), so a plan is applied at most once. Adds the
  actor, the error, the scrubbed log key, resource counts and the state serial after the run.
- `partner_settings`: `approval_policy` (`any_consultant` default, or `partner_admin`).
- `live_resource_reports`: append-only daily report rows.

The migration is data-free.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_PLAN_STATUSES = ("ready", "approved", "superseded")
NEW_PLAN_STATUSES = ("queued", "ready", "approved", "superseded", "failed", "stale")
ROLE_STATUSES = ("pending", "verified", "failed")
POLICIES = ("any_consultant", "partner_admin")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _uuid_pk() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def upgrade() -> None:
    # --- sandbox_accounts ---
    op.add_column("sandbox_accounts", sa.Column("name", sa.String(length=100)))
    op.add_column("sandbox_accounts", sa.Column("region", sa.String(length=30)))
    op.add_column("sandbox_accounts", sa.Column("plan_role_arn", sa.String(length=2048)))
    for column in ("plan_role_status", "apply_role_status"):
        op.add_column(
            "sandbox_accounts",
            sa.Column(column, sa.String(length=20), server_default="pending", nullable=False),
        )
        op.create_check_constraint(
            op.f(f"ck_sandbox_accounts_{column}"), "sandbox_accounts", _in(column, ROLE_STATUSES)
        )
    op.add_column("sandbox_accounts", sa.Column("verified_at", postgresql.TIMESTAMP(timezone=True)))
    op.add_column("sandbox_accounts", sa.Column("policy_template_version", sa.String(length=20)))
    op.add_column("sandbox_accounts", sa.Column("failure_reason", sa.String(length=200)))

    # --- deployment_plans ---
    for column in ("plan_hash", "plan_output_s3_key", "state_serial"):
        op.alter_column("deployment_plans", column, nullable=True)
    op.alter_column("deployment_plans", "status", server_default="queued")
    op.drop_constraint(op.f("ck_deployment_plans_status"), "deployment_plans", type_="check")
    op.create_check_constraint(
        op.f("ck_deployment_plans_status"), "deployment_plans", _in("status", NEW_PLAN_STATUSES)
    )
    op.add_column("deployment_plans", sa.Column("plan_file_s3_key", sa.String(length=1024)))
    op.add_column("deployment_plans", sa.Column("plan_json_s3_key", sa.String(length=1024)))
    op.add_column("deployment_plans", sa.Column("plan_file_sha256", sa.String(length=64)))
    op.create_check_constraint(
        op.f("ck_deployment_plans_plan_file_sha256_format"),
        "deployment_plans",
        "plan_file_sha256 IS NULL OR plan_file_sha256 ~ '^[0-9a-f]{64}$'",
    )
    op.add_column("deployment_plans", sa.Column("counts_json", postgresql.JSONB()))
    op.add_column("deployment_plans", sa.Column("terraform_version", sa.String(length=20)))
    op.add_column("deployment_plans", sa.Column("created_by", sa.UUID()))
    # The non-secret Terraform variables the plan was made with (the plan hash covers them).
    op.add_column(
        "deployment_plans",
        sa.Column(
            "variables_json",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("deployment_plans", sa.Column("error", sa.Text()))
    op.add_column("deployment_plans", sa.Column("stale_serial", sa.BigInteger()))
    op.create_foreign_key(
        op.f("fk_deployment_plans_created_by_partner_id_users"),
        "deployment_plans",
        "users",
        ["created_by", "partner_id"],
        ["id", "partner_id"],
    )
    op.create_check_constraint(
        op.f("ck_deployment_plans_ready_has_results"),
        "deployment_plans",
        "status NOT IN ('ready', 'approved', 'superseded', 'stale') OR ("
        "plan_hash IS NOT NULL AND plan_output_s3_key IS NOT NULL "
        "AND plan_file_s3_key IS NOT NULL AND plan_json_s3_key IS NOT NULL "
        "AND plan_file_sha256 IS NOT NULL "
        "AND state_serial IS NOT NULL AND counts_json IS NOT NULL "
        "AND terraform_version IS NOT NULL)",
    )
    op.execute("DROP TRIGGER deployment_plans_guard ON deployment_plans")
    op.execute("DROP FUNCTION lusiform_deployment_plans_guard()")
    op.execute(
        """
        CREATE FUNCTION lusiform_deployment_plans_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'deployment_plans is immutable: DELETE is not allowed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            -- Identity never changes.
            IF (NEW.id, NEW.partner_id, NEW.project_version_id, NEW.sandbox_account_id,
                NEW.action, NEW.created_at, NEW.created_by, NEW.variables_json)
               IS DISTINCT FROM
               (OLD.id, OLD.partner_id, OLD.project_version_id, OLD.sandbox_account_id,
                OLD.action, OLD.created_at, OLD.created_by, OLD.variables_json) THEN
                RAISE EXCEPTION 'deployment_plans is immutable: identity cannot change'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            -- The result (hash, serial, files, counts) is written once, when the plan goes
            -- queued -> ready, and never again.
            IF (NEW.plan_hash, NEW.plan_output_s3_key, NEW.plan_json_s3_key, NEW.plan_file_s3_key,
                NEW.plan_file_sha256, NEW.state_serial, NEW.counts_json, NEW.terraform_version)
               IS DISTINCT FROM
               (OLD.plan_hash, OLD.plan_output_s3_key, OLD.plan_json_s3_key, OLD.plan_file_s3_key,
                OLD.plan_file_sha256, OLD.state_serial, OLD.counts_json, OLD.terraform_version) THEN
                IF NOT (OLD.status = 'queued' AND NEW.status = 'ready'
                        AND OLD.plan_hash IS NULL) THEN
                    RAISE EXCEPTION 'deployment_plans is immutable: the result is fixed once set'
                        USING ERRCODE = 'restrict_violation';
                END IF;
            END IF;
            -- Status moves forward only.
            IF NEW.status <> OLD.status AND NOT (
                (OLD.status = 'queued' AND NEW.status IN ('ready', 'failed'))
                OR (OLD.status = 'ready' AND NEW.status IN ('approved', 'stale', 'superseded'))
                OR (OLD.status = 'approved' AND NEW.status IN ('stale', 'superseded'))
            ) THEN
                RAISE EXCEPTION 'deployment_plans: % -> % is not allowed', OLD.status, NEW.status
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER deployment_plans_guard BEFORE UPDATE OR DELETE ON deployment_plans "
        "FOR EACH ROW EXECUTE FUNCTION lusiform_deployment_plans_guard()"
    )

    # --- deployments ---
    op.add_column("deployments", sa.Column("created_by", sa.UUID()))
    op.add_column("deployments", sa.Column("error_code", sa.String(length=50)))
    op.add_column("deployments", sa.Column("error", sa.Text()))
    op.add_column("deployments", sa.Column("log_s3_key", sa.String(length=1024)))
    op.add_column("deployments", sa.Column("counts_json", postgresql.JSONB()))
    op.add_column("deployments", sa.Column("serial_after", sa.BigInteger()))
    op.create_foreign_key(
        op.f("fk_deployments_created_by_partner_id_users"),
        "deployments",
        "users",
        ["created_by", "partner_id"],
        ["id", "partner_id"],
    )
    # A plan is run at most once. A failed run needs a new plan: the state may have moved.
    op.create_unique_constraint(op.f("uq_deployments_plan_id"), "deployments", ["plan_id"])

    # --- partner_settings ---
    op.create_table(
        "partner_settings",
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column(
            "approval_policy", sa.String(length=30), server_default="any_consultant", nullable=False
        ),
        sa.Column("updated_by", sa.UUID()),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in("approval_policy", POLICIES), name=op.f("ck_partner_settings_approval_policy")
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"], ["partners.id"], name=op.f("fk_partner_settings_partner_id_partners")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by", "partner_id"],
            ["users.id", "users.partner_id"],
            name=op.f("fk_partner_settings_updated_by_partner_id_users"),
        ),
        sa.PrimaryKeyConstraint("partner_id", name=op.f("pk_partner_settings")),
    )

    # --- live_resource_reports ---
    op.create_table(
        "live_resource_reports",
        _uuid_pk(),
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("report_json", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"],
            ["partners.id"],
            name=op.f("fk_live_resource_reports_partner_id_partners"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_live_resource_reports")),
    )
    op.create_index(
        op.f("ix_live_resource_reports_partner_id"), "live_resource_reports", ["partner_id"]
    )
    op.execute(
        "CREATE TRIGGER live_resource_reports_no_mutation BEFORE UPDATE OR DELETE ON "
        "live_resource_reports FOR EACH ROW EXECUTE FUNCTION lusiform_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER live_resource_reports_no_truncate BEFORE TRUNCATE ON "
        "live_resource_reports FOR EACH STATEMENT EXECUTE FUNCTION lusiform_reject_mutation()"
    )


def downgrade() -> None:
    op.drop_table("live_resource_reports")
    op.drop_table("partner_settings")

    op.drop_constraint(op.f("uq_deployments_plan_id"), "deployments", type_="unique")
    op.drop_constraint(
        op.f("fk_deployments_created_by_partner_id_users"), "deployments", type_="foreignkey"
    )
    for column in (
        "serial_after",
        "counts_json",
        "log_s3_key",
        "error",
        "error_code",
        "created_by",
    ):
        op.drop_column("deployments", column)

    op.execute("DROP TRIGGER deployment_plans_guard ON deployment_plans")
    op.execute("DROP FUNCTION lusiform_deployment_plans_guard()")
    # Plans that never produced a result cannot exist under the old, stricter columns.
    op.execute(
        "DELETE FROM deployments WHERE plan_id IN "
        "(SELECT id FROM deployment_plans WHERE plan_hash IS NULL)"
    )
    op.execute("DELETE FROM deployment_plans WHERE plan_hash IS NULL")
    op.drop_constraint(
        op.f("ck_deployment_plans_ready_has_results"), "deployment_plans", type_="check"
    )
    op.drop_constraint(
        op.f("fk_deployment_plans_created_by_partner_id_users"),
        "deployment_plans",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_deployment_plans_plan_file_sha256_format"), "deployment_plans", type_="check"
    )
    for column in (
        "variables_json",
        "plan_file_sha256",
        "stale_serial",
        "error",
        "created_by",
        "terraform_version",
        "counts_json",
        "plan_json_s3_key",
        "plan_file_s3_key",
    ):
        op.drop_column("deployment_plans", column)
    op.execute(
        "UPDATE deployment_plans SET status = 'superseded' "
        "WHERE status IN ('stale', 'failed', 'queued')"
    )
    op.drop_constraint(op.f("ck_deployment_plans_status"), "deployment_plans", type_="check")
    op.create_check_constraint(
        op.f("ck_deployment_plans_status"), "deployment_plans", _in("status", OLD_PLAN_STATUSES)
    )
    op.alter_column("deployment_plans", "status", server_default="ready")
    for column in ("plan_hash", "plan_output_s3_key", "state_serial"):
        op.alter_column("deployment_plans", column, nullable=False)
    op.execute(
        """
        CREATE FUNCTION lusiform_deployment_plans_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'deployment_plans is immutable: DELETE is not allowed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (NEW.id, NEW.partner_id, NEW.project_version_id, NEW.sandbox_account_id,
                NEW.action, NEW.plan_hash, NEW.plan_output_s3_key, NEW.state_serial,
                NEW.created_at)
                IS DISTINCT FROM
               (OLD.id, OLD.partner_id, OLD.project_version_id, OLD.sandbox_account_id,
                OLD.action, OLD.plan_hash, OLD.plan_output_s3_key, OLD.state_serial,
                OLD.created_at) THEN
                RAISE EXCEPTION 'deployment_plans is immutable: only status may change'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER deployment_plans_guard BEFORE UPDATE OR DELETE ON deployment_plans "
        "FOR EACH ROW EXECUTE FUNCTION lusiform_deployment_plans_guard()"
    )

    for column in ("apply_role_status", "plan_role_status"):
        op.drop_constraint(op.f(f"ck_sandbox_accounts_{column}"), "sandbox_accounts", type_="check")
        op.drop_column("sandbox_accounts", column)
    for column in (
        "failure_reason",
        "policy_template_version",
        "verified_at",
        "plan_role_arn",
        "region",
        "name",
    ):
        op.drop_column("sandbox_accounts", column)
