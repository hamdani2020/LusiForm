"""Migrations 0002 (project/version columns) and 0003 (idempotency_keys) tests."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.data.models import Project, ProjectVersion
from tests.dbutil import alembic_config
from tests.test_schema_constraints import Seed, _partner, seed_partner_graph

HASH = "a" * 64


def _columns(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _fk_names(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {fk["name"] for fk in inspect(engine).get_foreign_keys(table) if fk["name"]}
    finally:
        engine.dispose()


# --- round trips ---

SOURCE_FK_PREFIX = "fk_project_versions_source_version_id"  # full name exceeds 63 chars


def _has_source_fk(url: str) -> bool:
    return any(n.startswith(SOURCE_FK_PREFIX) for n in _fk_names(url, "project_versions"))


def test_0002_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0001")
    assert not {"customer_name", "region"} & _columns(scratch_db_url, "projects")
    assert "source_version_id" not in _columns(scratch_db_url, "project_versions")

    command.upgrade(cfg, "0002")
    assert {"customer_name", "region"} <= _columns(scratch_db_url, "projects")
    assert "source_version_id" in _columns(scratch_db_url, "project_versions")
    assert _has_source_fk(scratch_db_url)

    command.downgrade(cfg, "0001")
    assert not {"customer_name", "region"} & _columns(scratch_db_url, "projects")
    assert "source_version_id" not in _columns(scratch_db_url, "project_versions")
    assert not _has_source_fk(scratch_db_url)

    command.upgrade(cfg, "0002")
    assert "source_version_id" in _columns(scratch_db_url, "project_versions")


def test_0004_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0003")
    assert not {"updated_by", "dismissed_suggestions"} & _columns(scratch_db_url, "intake_drafts")

    command.upgrade(cfg, "0004")
    assert {"updated_by", "dismissed_suggestions"} <= _columns(scratch_db_url, "intake_drafts")

    command.downgrade(cfg, "0003")
    assert not {"updated_by", "dismissed_suggestions"} & _columns(scratch_db_url, "intake_drafts")

    command.upgrade(cfg, "0004")
    assert "updated_by" in _columns(scratch_db_url, "intake_drafts")


def test_0003_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0002")
    assert "idempotency_keys" not in _tables(scratch_db_url)

    command.upgrade(cfg, "0003")
    assert "idempotency_keys" in _tables(scratch_db_url)

    command.downgrade(cfg, "0002")
    assert "idempotency_keys" not in _tables(scratch_db_url)
    assert {"customer_name", "region"} <= _columns(scratch_db_url, "projects")  # 0002 intact

    command.upgrade(cfg, "0003")
    assert "idempotency_keys" in _tables(scratch_db_url)


# --- version uniqueness ---


def _version(seed: Seed, number: int, **extra: object) -> ProjectVersion:
    return ProjectVersion(
        partner_id=seed.partner_id,
        project_id=seed.project_id,
        number=number,
        template_version_id=seed.template_id,
        intake_json={},
        parameters_json={},
        created_by=seed.user_id,
        **extra,
    )


def test_version_number_unique_per_project(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)  # creates version 1
    with Session(migrated_engine) as s:
        s.add(_version(seed, 1))
        with pytest.raises(IntegrityError, match="uq_project_versions_project_id_number"):
            s.flush()
    with Session(migrated_engine) as s:  # the next number is fine
        s.add(_version(seed, 2))
        s.flush()


def test_version_number_may_repeat_across_projects(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    with Session(migrated_engine) as s:
        other = Project(
            partner_id=seed.partner_id,
            name="second",
            customer_name="cust",
            region="us-east-1",
            created_by=seed.user_id,
        )
        s.add(other)
        s.flush()
        s.add(
            ProjectVersion(
                partner_id=seed.partner_id,
                project_id=other.id,
                number=1,
                template_version_id=seed.template_id,
                intake_json={},
                parameters_json={},
                created_by=seed.user_id,
            )
        )
        s.flush()


# --- new project columns ---


@pytest.mark.parametrize("column", ["customer_name", "region"])
def test_project_new_columns_are_not_null(migrated_engine: Engine, column: str) -> None:
    seed = seed_partner_graph(migrated_engine)
    values = {
        "id": uuid.uuid4(),
        "pid": seed.partner_id,
        "uid": seed.user_id,
        "customer_name": "cust",
        "region": "us-east-1",
        column: None,
    }
    with pytest.raises(IntegrityError, match=column), migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects (id, partner_id, name, customer_name, region, created_by) "
                "VALUES (:id, :pid, 'p', :customer_name, :region, :uid)"
            ),
            values,
        )


# --- source_version_id ---


def test_source_version_is_optional_and_may_reference_same_partner(
    migrated_engine: Engine,
) -> None:
    seed = seed_partner_graph(migrated_engine)
    with Session(migrated_engine) as s:
        first = _version(seed, 2)  # no source: NULL is allowed
        s.add(first)
        s.flush()
        assert first.source_version_id is None
        s.add(_version(seed, 3, source_version_id=seed.version_id))
        s.flush()


def test_source_version_must_be_in_same_partner(migrated_engine: Engine) -> None:
    mine = seed_partner_graph(migrated_engine)
    theirs = seed_partner_graph(migrated_engine)
    with Session(migrated_engine) as s:
        s.add(_version(mine, 2, source_version_id=theirs.version_id))
        with pytest.raises(IntegrityError, match="fk_project_versions_source_version_id"):
            s.flush()


def test_source_version_must_exist(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    with Session(migrated_engine) as s:
        s.add(_version(seed, 2, source_version_id=uuid.uuid4()))
        with pytest.raises(IntegrityError, match="fk_project_versions_source_version_id"):
            s.flush()


# --- idempotency_keys ---


def _insert_key(engine: Engine, partner_id: uuid.UUID, key: str, route: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO idempotency_keys "
                "(partner_id, key, route, request_hash, response_status, response_json) "
                "VALUES (:pid, :key, :route, :hash, 201, '{}'::jsonb)"
            ),
            {"pid": partner_id, "key": key, "route": route, "hash": HASH},
        )


def test_idempotency_key_unique_per_partner_key_route(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as s:
        a, b = _partner(s), _partner(s)
        s.commit()
        a_id, b_id = a.id, b.id

    _insert_key(migrated_engine, a_id, "k1", "POST /api/projects")
    with pytest.raises(IntegrityError, match="uq_idempotency_keys_partner_id_key_route"):
        _insert_key(migrated_engine, a_id, "k1", "POST /api/projects")
    # Same key on another route, or from another partner, is a different entry.
    _insert_key(migrated_engine, a_id, "k1", "POST /api/projects/x/versions")
    _insert_key(migrated_engine, b_id, "k1", "POST /api/projects")


def test_idempotency_key_defaults_and_checks(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as s:
        p = _partner(s)
        s.commit()
        pid = p.id
    with pytest.raises(IntegrityError, match="ck_idempotency_keys_key_not_empty"):
        _insert_key(migrated_engine, pid, "", "r")
    with (
        pytest.raises(IntegrityError, match="ck_idempotency_keys_request_hash_format"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO idempotency_keys "
                "(partner_id, key, route, request_hash, response_status, response_json) "
                "VALUES (:pid, 'k', 'r', 'nothex', 200, '{}'::jsonb)"
            ),
            {"pid": pid},
        )
    _insert_key(migrated_engine, pid, "ok", "r")
    with migrated_engine.connect() as conn:
        hours = conn.execute(
            text("SELECT extract(epoch FROM expires_at - created_at) / 3600 FROM idempotency_keys")
        ).scalar_one()
    assert float(hours) == pytest.approx(24, abs=0.01)
