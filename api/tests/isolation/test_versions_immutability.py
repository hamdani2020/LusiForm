"""Immutability and the numbering retry of cut versions (intake-and-versions task 5.4).

Numbering, idempotent replay, concurrency, template choice and compare are covered in
`test_versions_api.py` and `test_versions_compare.py`.

Known gap, not fixed here: the cut path derives parameters but does not validate them
against the full parameter schema. Task 6.1 owns the parameter validator.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.enums import Role
from tests.isolation.test_versions_api import COMPLETE, _cut, _project, templates  # noqa: F401
from tests.isolation.world import World


def _stored(world: World, vid: str) -> tuple[str, str]:
    with world.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT intake_json::text, parameters_json::text "
                "FROM project_versions WHERE id = :i"
            ),
            {"i": vid},
        ).one()
    return row[0], row[1]


def test_editing_the_draft_after_a_cut_leaves_the_version_unchanged(world: World) -> None:
    pid = _project(world)
    h = world.a[Role.CONSULTANT].headers
    cut = _cut(world, pid).json()
    before = _stored(world, cut["id"])

    edited = {**COMPLETE, "expected_users": 9_999, "availability_target": "99.5"}
    client = world.client()
    saved = client.put(f"/api/projects/{pid}/intake", headers=h, json={"intake": edited})
    assert saved.status_code == 200, saved.json()

    assert _stored(world, cut["id"]) == before
    opened = client.get(f"/api/projects/{pid}/versions/{cut['id']}", headers=h)
    assert opened.json() == cut
    assert opened.json()["intake"]["expected_users"] == COMPLETE["expected_users"]

    # A later cut picks up the edit and gets the next number; v1 stays as it was.
    second = _cut(world, pid).json()
    assert second["number"] == 2
    assert second["intake"]["expected_users"] == 9_999
    assert _stored(world, cut["id"]) == before


def test_the_database_refuses_update_and_delete_of_a_cut_version(world: World) -> None:
    pid = _project(world)
    vid = _cut(world, pid).json()["id"]
    before = _stored(world, vid)

    statements = [
        "UPDATE project_versions SET intake_json = '{}'::jsonb WHERE id = :i",
        "UPDATE project_versions SET parameters_json = '{}'::jsonb WHERE id = :i",
        "DELETE FROM project_versions WHERE id = :i",
    ]
    for sql in statements:
        with world.engine.connect() as conn, pytest.raises(DBAPIError):
            conn.execute(text(sql), {"i": vid})
            conn.commit()

    assert _stored(world, vid) == before


def _stale_max(repo: Any, times: int) -> None:
    """Make the next `times` `max(number)` reads return 0, as if another cut had just won."""
    session = repo._session
    real = session.execute
    left = {"n": times}

    class _Zero:
        def scalar_one(self) -> int:
            return 0

    def execute(stmt: Any, *args: Any, **kwargs: Any) -> Any:
        if left["n"] > 0 and "max(project_versions.number)" in str(stmt):
            left["n"] -= 1
            return _Zero()
        return real(stmt, *args, **kwargs)

    session.execute = execute


def _template_id(world: World) -> uuid.UUID:
    with world.engine.connect() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text("SELECT id FROM template_versions WHERE version = '99.0.0'")
                ).scalar_one()
            )
        )


def test_create_retries_once_when_the_number_is_taken(world: World) -> None:
    pid = _project(world)
    _cut(world, pid)  # v1 exists, so a stale max of 0 proposes a duplicate number 1
    ctx = world.a[Role.CONSULTANT].ctx
    with world.db.tenant(ctx) as repos:
        _stale_max(repos.project_versions, times=1)
        row = repos.project_versions.create(
            uuid.UUID(pid),
            template_version_id=_template_id(world),
            intake_json={"k": 1},
            parameters_json={"p": 1},
        )
        assert row.number == 2


def test_create_raises_when_the_conflict_repeats(world: World) -> None:
    pid = _project(world)
    _cut(world, pid)
    ctx = world.a[Role.CONSULTANT].ctx
    with pytest.raises(IntegrityError), world.db.tenant(ctx) as repos:
        _stale_max(repos.project_versions, times=2)
        repos.project_versions.create(
            uuid.UUID(pid),
            template_version_id=_template_id(world),
            intake_json={"k": 1},
            parameters_json={"p": 1},
        )
    with world.engine.connect() as conn:
        count = conn.execute(
            text("SELECT count(*) FROM project_versions WHERE project_id = :p"), {"p": pid}
        ).scalar_one()
    assert count == 1
