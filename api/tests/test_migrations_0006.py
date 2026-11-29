"""Migration 0006: job kinds, validation run status, validation_findings (task 1.2)."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.dbutil import alembic_config
from tests.test_schema_constraints import Seed, _partner, seed_partner_graph

RUN_COLUMNS = {"status", "validation_job_id"}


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


def test_0006_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0005")
    assert "kind" not in _columns(scratch_db_url, "generation_jobs")
    assert not RUN_COLUMNS & _columns(scratch_db_url, "validation_runs")
    assert "validation_findings" not in _tables(scratch_db_url)

    command.upgrade(cfg, "0006")
    assert "kind" in _columns(scratch_db_url, "generation_jobs")
    assert _columns(scratch_db_url, "validation_runs") >= RUN_COLUMNS
    assert "validation_findings" in _tables(scratch_db_url)

    command.downgrade(cfg, "0005")
    assert "kind" not in _columns(scratch_db_url, "generation_jobs")
    assert not RUN_COLUMNS & _columns(scratch_db_url, "validation_runs")
    assert "validation_findings" not in _tables(scratch_db_url)
    assert "price_cache" in _tables(scratch_db_url)  # 0005 intact

    command.upgrade(cfg, "0006")
    assert "validation_findings" in _tables(scratch_db_url)


# --- generation_jobs.kind ---


def _job(engine: Engine, seed: Seed, **extra: str) -> uuid.UUID:
    columns = ", ".join(["partner_id", "project_version_id", *extra])
    values = ", ".join([":p", ":v", *(f":{k}" for k in extra)])
    with engine.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text(
                        f"INSERT INTO generation_jobs ({columns}) VALUES ({values}) RETURNING id"  # noqa: S608
                    ),
                    {"p": seed.partner_id, "v": seed.version_id, **extra},
                ).scalar_one()
            )
        )


def test_a_job_defaults_to_generate_and_only_knows_three_kinds(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    job_id = _job(migrated_engine, seed)
    with migrated_engine.connect() as conn:
        got = conn.execute(text("SELECT kind FROM generation_jobs WHERE id = :i"), {"i": job_id})
        assert got.scalar_one() == "generate"
    for kind in ("validate", "package"):
        _job(migrated_engine, seed, kind=kind)
    with pytest.raises(IntegrityError, match="ck_generation_jobs_kind"):
        _job(migrated_engine, seed, kind="deploy")


# --- validation_runs ---


def _run(engine: Engine, seed: Seed, **overrides: object) -> uuid.UUID:
    values: dict[str, object] = {
        "p": seed.partner_id,
        "v": seed.version_id,
        "tool": "tflint",
        "exit": 0,
        **overrides,
    }
    columns = "partner_id, project_version_id, tool, tool_version, exit_code, severity_counts_json"
    extra_cols = ""
    extra_vals = ""
    for column in ("status", "validation_job_id"):
        if column in values:
            extra_cols += f", {column}"
            extra_vals += f", :{column}"
            values[column] = values.pop(column)
    with engine.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text(
                        f"INSERT INTO validation_runs ({columns}{extra_cols}) "  # noqa: S608
                        f"VALUES (:p, :v, :tool, '1', :exit, '{{}}'::jsonb{extra_vals}) "
                        "RETURNING id"
                    ),
                    values,
                ).scalar_one()
            )
        )


def test_a_run_without_a_status_reads_as_errored(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    run = _run(migrated_engine, seed)
    with migrated_engine.connect() as conn:
        got = conn.execute(text("SELECT status FROM validation_runs WHERE id = :i"), {"i": run})
        assert got.scalar_one() == "errored"  # fail closed


@pytest.mark.parametrize("status", ["passed", "failed", "errored"])
def test_run_statuses(migrated_engine: Engine, status: str) -> None:
    seed = seed_partner_graph(migrated_engine)
    _run(migrated_engine, seed, status=status)


def test_a_run_status_must_be_known(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    with pytest.raises(IntegrityError, match="ck_validation_runs_status"):
        _run(migrated_engine, seed, status="skipped")


def test_a_run_points_at_a_job_of_its_own_partner_only(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    other = seed_partner_graph(migrated_engine)
    mine = _job(migrated_engine, seed, kind="validate")
    foreign = _job(migrated_engine, other, kind="validate")
    _run(migrated_engine, seed, status="passed", validation_job_id=mine)
    with pytest.raises(IntegrityError, match="fk_validation_runs_validation_job_id"):
        _run(migrated_engine, seed, status="passed", validation_job_id=foreign)


def test_runs_stay_append_only(migrated_engine: Engine) -> None:
    seed = seed_partner_graph(migrated_engine)
    run = _run(migrated_engine, seed, status="passed")
    with pytest.raises(DBAPIError, match="append-only"), migrated_engine.begin() as conn:
        conn.execute(text("UPDATE validation_runs SET status = 'failed' WHERE id = :i"), {"i": run})


# --- validation_findings ---


def _finding(engine: Engine, seed: Seed, run: uuid.UUID, **overrides: object) -> uuid.UUID:
    values: dict[str, object] = {
        "p": seed.partner_id,
        "v": seed.version_id,
        "r": run,
        "tool": "checkov",
        "rule": "CKV_AWS_1",
        "sev": "HIGH",
        "msg": "a message",
        "file": "main.tf",
        "line": 10,
        **overrides,
    }
    with engine.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text(
                        "INSERT INTO validation_findings (partner_id, project_version_id, run_id, "
                        "tool, rule_id, severity, message, file, line) "
                        "VALUES (:p, :v, :r, :tool, :rule, :sev, :msg, :file, :line) RETURNING id"
                    ),
                    values,
                ).scalar_one()
            )
        )


@pytest.fixture
def seeded(migrated_engine: Engine) -> tuple[Engine, Seed, uuid.UUID]:
    seed = seed_partner_graph(migrated_engine)
    return migrated_engine, seed, _run(migrated_engine, seed, status="failed")


def test_findings_reject_update_delete_and_truncate(
    seeded: tuple[Engine, Seed, uuid.UUID],
) -> None:
    engine, seed, run = seeded
    finding = _finding(engine, seed, run)
    for sql in (
        "UPDATE validation_findings SET severity = 'LOW' WHERE id = :i",
        "DELETE FROM validation_findings WHERE id = :i",
        "TRUNCATE validation_findings",
    ):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(text(sql), {"i": finding})
    with engine.connect() as conn:
        left = conn.execute(
            text("SELECT count(*) FROM validation_findings WHERE id = :i"), {"i": finding}
        )
        assert left.scalar_one() == 1


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"sev": "CRITICAL"}, "ck_validation_findings_severity"),
        ({"sev": "high"}, "ck_validation_findings_severity"),
        ({"line": 0}, "ck_validation_findings_line_positive"),
        ({"rule": ""}, "ck_validation_findings_tool_and_rule_not_empty"),
        ({"tool": ""}, "ck_validation_findings_tool_and_rule_not_empty"),
    ],
)
def test_finding_checks(
    seeded: tuple[Engine, Seed, uuid.UUID], overrides: dict[str, object], constraint: str
) -> None:
    engine, seed, run = seeded
    with pytest.raises(IntegrityError, match=constraint):
        _finding(engine, seed, run, **overrides)


def test_a_finding_may_have_no_file_or_line(seeded: tuple[Engine, Seed, uuid.UUID]) -> None:
    engine, seed, run = seeded
    _finding(engine, seed, run, file=None, line=None)


def test_a_finding_cannot_cross_partners(seeded: tuple[Engine, Seed, uuid.UUID]) -> None:
    engine, seed, run = seeded
    with Session(engine) as s:
        stranger = _partner(s)
        s.commit()
        stranger_id = stranger.id
    with pytest.raises(IntegrityError, match="fk_validation_findings"):
        _finding(engine, seed, run, p=stranger_id)
    other = seed_partner_graph(engine)
    other_run = _run(engine, other, status="failed")
    with pytest.raises(IntegrityError, match="fk_validation_findings_run_id"):
        _finding(engine, seed, other_run)  # my version, another partner's run
