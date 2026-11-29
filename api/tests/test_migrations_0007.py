"""Migration 0007: the diagram job kind and the diagram result columns (diagram task 1.1)."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.dbutil import alembic_config
from tests.test_migrations_0006 import _job
from tests.test_schema_constraints import Seed, seed_partner_graph

NEW_COLUMNS = {
    "diagram_job_id",
    "mismatches_json",
    "validation_problems_json",
    "drawio_sha256",
    "svg_sha256",
}


def _columns(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns("diagram_artifacts")}
    finally:
        engine.dispose()


def test_0007_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0006")
    assert not NEW_COLUMNS & _columns(scratch_db_url)
    command.upgrade(cfg, "0007")
    assert _columns(scratch_db_url) >= NEW_COLUMNS
    command.downgrade(cfg, "0006")
    assert not NEW_COLUMNS & _columns(scratch_db_url)
    command.upgrade(cfg, "0007")
    assert _columns(scratch_db_url) >= NEW_COLUMNS


def test_a_diagram_job_is_a_known_kind(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    _job(migrated_engine, seed, kind="diagram")
    with pytest.raises(IntegrityError, match="ck_generation_jobs_kind"):
        _job(migrated_engine, seed, kind="deploy")


def _diagram(engine: Engine, seed: Seed, **extra: object) -> uuid.UUID:
    columns = ", ".join(["partner_id", "project_version_id", *extra])
    values = ", ".join([":p", ":v", *(f":{k}" for k in extra)])
    with engine.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text(
                        f"INSERT INTO diagram_artifacts ({columns}) VALUES ({values}) RETURNING id"  # noqa: S608
                    ),
                    {"p": seed.partner_id, "v": seed.version_id, **extra},
                ).scalar_one()
            )
        )


def test_a_new_diagram_row_reads_as_pending_with_no_mismatches(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    row = _diagram(migrated_engine, seed)
    with migrated_engine.connect() as conn:
        got = conn.execute(
            text(
                "SELECT validation_status, parity_status, mismatches_json::text, "
                "validation_problems_json::text FROM diagram_artifacts WHERE id = :i"
            ),
            {"i": row},
        ).one()
    assert tuple(got) == ("pending", "pending", "[]", "[]")


def test_a_diagram_names_a_job_of_its_own_partner_only(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    other = seed_partner_graph(migrated_engine)
    mine = _job(migrated_engine, seed, kind="diagram")
    foreign = _job(migrated_engine, other, kind="diagram")
    _diagram(migrated_engine, seed, diagram_job_id=mine)
    with pytest.raises(IntegrityError, match="fk_diagram_artifacts_diagram_job_id"):
        _diagram(migrated_engine, seed, diagram_job_id=foreign)


def test_file_hashes_must_be_sha256(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    _diagram(migrated_engine, seed, drawio_sha256="a" * 64, svg_sha256="b" * 64)
    with pytest.raises(IntegrityError, match="drawio_sha256_format"):
        _diagram(migrated_engine, seed, drawio_sha256="nope")
    with pytest.raises(IntegrityError, match="svg_sha256_format"):
        _diagram(migrated_engine, seed, svg_sha256="A" * 64)
