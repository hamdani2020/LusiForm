"""Migration 0008: sandbox deployment columns, plan guard, deployments and settings."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.dbutil import alembic_config
from tests.test_schema_constraints import SHA, seed_partner_graph

PLAN_COLUMNS = {
    "plan_file_s3_key",
    "plan_json_s3_key",
    "plan_file_sha256",
    "counts_json",
    "terraform_version",
    "created_by",
    "error",
    "stale_serial",
    "variables_json",
}


def _tables(url: str) -> tuple[set[str], set[str]]:
    engine = create_engine(url)
    try:
        insp = inspect(engine)
        return (
            {c["name"] for c in insp.get_columns("deployment_plans")},
            set(insp.get_table_names()),
        )
    finally:
        engine.dispose()


def test_0008_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0007")
    columns, tables = _tables(scratch_db_url)
    assert not PLAN_COLUMNS & columns and "partner_settings" not in tables
    command.upgrade(cfg, "0008")
    columns, tables = _tables(scratch_db_url)
    assert columns >= PLAN_COLUMNS and {"partner_settings", "live_resource_reports"} <= tables
    command.downgrade(cfg, "0007")
    columns, tables = _tables(scratch_db_url)
    assert not PLAN_COLUMNS & columns and "partner_settings" not in tables
    command.upgrade(cfg, "0008")


def _plan(engine: Engine, seed_ids: dict[str, object], **values: object) -> uuid.UUID:
    cols = ["partner_id", "project_version_id", "sandbox_account_id", "action", *values]
    sql = (
        f"INSERT INTO deployment_plans ({', '.join(cols)}) "  # noqa: S608
        f"VALUES ({', '.join(':' + c for c in cols)}) RETURNING id"
    )
    with engine.begin() as conn:
        return uuid.UUID(
            str(conn.execute(text(sql), {**seed_ids, "action": "apply", **values}).scalar_one())
        )


def _ids(engine: Engine) -> dict[str, object]:
    seed = seed_partner_graph(engine)
    return {
        "partner_id": seed.partner_id,
        "project_version_id": seed.version_id,
        "sandbox_account_id": seed.sandbox_id,
    }


READY = {
    "status": "ready",
    "plan_hash": SHA,
    "plan_output_s3_key": "t",
    "plan_json_s3_key": "j",
    "plan_file_s3_key": "f",
    "plan_file_sha256": SHA,
    "state_serial": 1,
    "counts_json": '{"add": 1}',
    "terraform_version": "1.10.5",
}


def _run(engine: Engine, sql: str, **p: object) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), p)


def test_a_new_plan_is_queued_with_no_result(migrated_engine: Engine) -> None:
    pid = _plan(migrated_engine, _ids(migrated_engine))
    with migrated_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, plan_hash, state_serial FROM deployment_plans WHERE id = :i"),
            {"i": pid},
        ).one()
    assert tuple(row) == ("queued", None, None)


def test_a_ready_plan_must_carry_every_result_field(migrated_engine: Engine) -> None:
    ids = _ids(migrated_engine)
    with pytest.raises(IntegrityError, match="ready_has_results"):
        _plan(migrated_engine, ids, status="ready")
    for missing in ("plan_hash", "plan_file_sha256", "state_serial", "terraform_version"):
        values = {k: v for k, v in READY.items() if k != missing}
        with pytest.raises(IntegrityError, match="ready_has_results"):
            _plan(migrated_engine, ids, **values)


def test_the_result_is_written_once_when_the_plan_becomes_ready(migrated_engine: Engine) -> None:
    pid = _plan(migrated_engine, _ids(migrated_engine))
    _run(
        migrated_engine,
        "UPDATE deployment_plans SET status='ready', plan_hash=:h, plan_output_s3_key='t',"
        " plan_json_s3_key='j', plan_file_s3_key='f', plan_file_sha256=:h, state_serial=2,"
        " counts_json='{}', terraform_version='1.10.5' WHERE id=:i",
        h=SHA,
        i=pid,
    )
    for change in (
        "plan_hash = repeat('e', 64)",
        "state_serial = 3",
        "plan_file_sha256 = repeat('e', 64)",
        "variables_json = '{\"x\": 1}'",
        "action = 'destroy'",
    ):
        with pytest.raises(IntegrityError):
            _run(migrated_engine, f"UPDATE deployment_plans SET {change} WHERE id = :i", i=pid)  # noqa: S608


def test_a_plan_status_only_moves_forward(migrated_engine: Engine) -> None:
    ids = _ids(migrated_engine)
    queued = _plan(migrated_engine, ids)
    with pytest.raises(IntegrityError, match="not allowed"):
        _run(migrated_engine, "UPDATE deployment_plans SET status='stale' WHERE id=:i", i=queued)
    ready = _plan(migrated_engine, ids, **READY)
    _run(migrated_engine, "UPDATE deployment_plans SET status='stale' WHERE id=:i", i=ready)
    for back in ("ready", "queued", "superseded"):
        with pytest.raises(IntegrityError):
            sql = f"UPDATE deployment_plans SET status='{back}' WHERE id=:i"  # noqa: S608
            _run(migrated_engine, sql, i=ready)


def test_a_plan_runs_at_most_once_and_approvals_are_append_only(migrated_engine: Engine) -> None:
    ids = _ids(migrated_engine)
    pid = _plan(migrated_engine, ids, **READY)
    with migrated_engine.connect() as conn:
        user = conn.execute(
            text("SELECT id FROM users WHERE partner_id=:p"), {"p": ids["partner_id"]}
        ).scalar_one()
    sql = (
        "INSERT INTO deployments (partner_id, plan_id, action, created_by) "
        "VALUES (:p, :i, 'apply', :u)"
    )
    _run(migrated_engine, sql, p=ids["partner_id"], i=pid, u=user)
    with pytest.raises(IntegrityError, match="uq_deployments_plan_id"):
        _run(migrated_engine, sql, p=ids["partner_id"], i=pid, u=user)
    _run(
        migrated_engine,
        "INSERT INTO plan_approvals (partner_id, plan_id, plan_hash, approved_by) "
        "VALUES (:p, :i, :h, :u)",
        p=ids["partner_id"],
        i=pid,
        h=SHA,
        u=user,
    )
    with pytest.raises(IntegrityError):
        _run(migrated_engine, "DELETE FROM plan_approvals WHERE plan_id=:i", i=pid)
    with pytest.raises(IntegrityError):
        _run(
            migrated_engine,
            "UPDATE plan_approvals SET approved_by=:u WHERE plan_id=:i",
            i=pid,
            u=user,
        )


def test_role_statuses_and_approval_policy_are_checked(migrated_engine: Engine) -> None:
    ids = _ids(migrated_engine)
    with pytest.raises(IntegrityError):
        _run(
            migrated_engine,
            "UPDATE sandbox_accounts SET plan_role_status='maybe' WHERE id=:i",
            i=ids["sandbox_account_id"],
        )
    with pytest.raises(IntegrityError):
        _run(
            migrated_engine,
            "INSERT INTO partner_settings (partner_id, approval_policy) VALUES (:p, 'anyone')",
            p=ids["partner_id"],
        )
    _run(
        migrated_engine,
        "INSERT INTO partner_settings (partner_id, approval_policy) VALUES (:p, 'partner_admin')",
        p=ids["partner_id"],
    )
