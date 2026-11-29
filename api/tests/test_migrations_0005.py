"""Migration 0005 (generation pipeline tables): outbox, assumption_defaults, price_cache."""

from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tests.dbutil import alembic_config
from tests.test_schema_constraints import _partner

HASH = "b" * 64
NEW_TABLES = {"outbox", "assumption_defaults", "price_cache"}
PLATFORM_KEYS = {
    "requests_per_month",
    "database_storage_gb",
    "data_transfer_out_gb",
    "runtime_hours_per_month",
    "avg_log_bytes_per_request",
}


def _tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_0005_round_trip(scratch_db_url: str) -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "0004")
    assert not NEW_TABLES & _tables(scratch_db_url)

    command.upgrade(cfg, "0005")
    assert _tables(scratch_db_url) >= NEW_TABLES

    command.downgrade(cfg, "0004")
    assert not NEW_TABLES & _tables(scratch_db_url)
    assert "idempotency_keys" in _tables(scratch_db_url)  # 0003 and 0004 intact

    command.upgrade(cfg, "0005")
    assert _tables(scratch_db_url) >= NEW_TABLES


# --- assumption_defaults ---


def test_platform_default_row_exists_with_every_assumption(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT values_json FROM assumption_defaults WHERE partner_id IS NULL")
        ).all()
    assert len(rows) == 1
    values = rows[0][0]
    assert set(values) == PLATFORM_KEYS
    assert all(isinstance(v, int) and v > 0 for v in values.values())
    assert values["runtime_hours_per_month"] == 730


def test_only_one_platform_default(migrated_engine: Engine) -> None:
    with (
        pytest.raises(IntegrityError, match="uq_assumption_defaults_platform"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(
            text("INSERT INTO assumption_defaults (partner_id, values_json) VALUES (NULL, '{}')")
        )


def test_one_default_per_partner_and_it_must_exist(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as s:
        p = _partner(s)
        s.commit()
        pid = p.id
    insert = text("INSERT INTO assumption_defaults (partner_id, values_json) VALUES (:p, '{}')")
    with migrated_engine.begin() as conn:
        conn.execute(insert, {"p": pid})
    with (
        pytest.raises(IntegrityError, match="uq_assumption_defaults_partner"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(insert, {"p": pid})
    with (
        pytest.raises(IntegrityError, match="fk_assumption_defaults_partner_id_partners"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(insert, {"p": "00000000-0000-0000-0000-000000000000"})


# --- price_cache ---


def test_price_cache_is_platform_global(migrated_engine: Engine) -> None:
    columns = {c["name"] for c in inspect(migrated_engine).get_columns("price_cache")}
    assert "partner_id" not in columns
    assert {
        "region",
        "service_code",
        "filter_hash",
        "unit_price_usd",
        "unit",
        "raw_sku",
        "fetched_at",
    } <= columns


def _price(conn: object, **overrides: object) -> None:
    values: dict[str, object] = {
        "region": "us-east-1",
        "service_code": "AmazonRDS",
        "filter_hash": HASH,
        "price": "0.0170000000",
        "unit": "Hrs",
        "fetched_at": datetime.now(UTC),
        **overrides,
    }
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO price_cache (region, service_code, filter_hash, unit_price_usd, unit, "
            "fetched_at) VALUES (:region, :service_code, :filter_hash, :price, :unit, :fetched_at)"
        ),
        values,
    )


def test_price_cache_key_is_region_service_and_filter(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as conn:
        _price(conn)
        _price(conn, region="eu-west-1")  # other region
        _price(conn, service_code="AWSELB")  # other service
        _price(conn, filter_hash="c" * 64)  # other filters
    with pytest.raises(IntegrityError, match="pk_price_cache"), migrated_engine.begin() as conn:
        _price(conn)


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"filter_hash": "nothex"}, "ck_price_cache_filter_hash_format"),
        ({"price": "-0.01"}, "ck_price_cache_price_non_negative"),
        ({"region": ""}, "ck_price_cache_keys_not_empty"),
    ],
)
def test_price_cache_checks(
    migrated_engine: Engine, overrides: dict[str, object], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint), migrated_engine.begin() as conn:
        _price(conn, **overrides)


def test_price_cache_keeps_ten_decimal_places(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as conn:
        _price(conn, price="0.0000166667")
    with migrated_engine.connect() as conn:
        stored = conn.execute(text("SELECT unit_price_usd FROM price_cache")).scalar_one()
    assert str(stored) == "0.0000166667"


# --- outbox ---


def test_outbox_row_defaults_and_checks(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as s:
        p = _partner(s)
        s.commit()
        pid = p.id
    insert = text("INSERT INTO outbox (partner_id, queue, payload_json) VALUES (:p, :q, '{}')")
    with migrated_engine.begin() as conn:
        conn.execute(insert, {"p": pid, "q": "jobs"})
    with migrated_engine.connect() as conn:
        row = conn.execute(
            text("SELECT attempts, published_at, last_error, created_at FROM outbox")
        ).one()
    assert row.attempts == 0
    assert row.published_at is None
    assert row.last_error is None
    assert row.created_at is not None

    with (
        pytest.raises(IntegrityError, match="ck_outbox_queue_not_empty"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(insert, {"p": pid, "q": ""})
    with (
        pytest.raises(IntegrityError, match="fk_outbox_partner_id_partners"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(insert, {"p": "00000000-0000-0000-0000-000000000000", "q": "jobs"})
    with (
        pytest.raises(IntegrityError, match="ck_outbox_attempts_non_negative"),
        migrated_engine.begin() as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO outbox (partner_id, queue, payload_json, attempts) "
                "VALUES (:p, 'jobs', '{}', -1)"
            ),
            {"p": pid},
        )
