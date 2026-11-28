"""Intake draft endpoints (intake-and-versions task 4.2)."""

import logging
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from app.enums import Role
from tests.isolation.world import World

NOTES = "SECRET-NOTES-9f3c do not log"


def _project(world: World, region: str = "eu-west-1") -> str:
    r = world.client().post(
        "/api/projects",
        headers=world.a[Role.CONSULTANT].headers,
        json={"name": "Checkout", "customer_name": "Acme", "region": region},
    )
    assert r.status_code == 201
    return str(r.json()["id"])


def _put(world: World, pid: str, body: dict[str, Any], role: Role = Role.CONSULTANT) -> Any:
    return world.client().put(
        f"/api/projects/{pid}/intake",
        headers={**world.a[role].headers, "Idempotency-Key": uuid.uuid4().hex},
        json=body,
    )


def _get(world: World, pid: str, role: Role = Role.CONSULTANT) -> Any:
    return world.client().get(f"/api/projects/{pid}/intake", headers=world.a[role].headers)


def test_get_without_a_draft_returns_region_only(world: World) -> None:
    body = _get(world, _project(world)).json()
    assert body == {
        "intake": {"region": "eu-west-1"},
        "dismissed_suggestions": [],
        "updated_at": None,
        "updated_by": None,
        "updated_by_name": None,
    }


def test_partial_saves_merge_and_record_last_saved(world: World) -> None:
    pid = _project(world)
    first = _put(world, pid, {"intake": {"expected_users": 50}})
    assert first.status_code == 200
    second = _put(world, pid, {"intake": {"availability_target": "99.9"}})
    body = second.json()
    assert body["intake"] == {
        "expected_users": 50,
        "availability_target": "99.9",
        "region": "eu-west-1",
    }
    consultant = world.a[Role.CONSULTANT]
    assert body["updated_by"] == str(consultant.ctx.user_id)
    assert body["updated_by_name"]
    assert body["updated_at"]
    assert _get(world, pid, Role.PARTNER_ADMIN).json() == body  # readable by any role
    with world.engine.connect() as conn:
        rows = conn.execute(
            text("SELECT count(*) FROM intake_drafts WHERE project_id = :p"), {"p": pid}
        ).scalar_one()
    assert rows == 1


@pytest.mark.parametrize(
    ("intake", "field"),
    [
        ({"expected_users": 0}, "expected_users"),
        ({"peak_multiplier": 50}, "peak_multiplier"),
        ({"workload_type": "mainframe"}, "workload_type"),
        ({"notes": "x" * 4001}, "notes"),
        ({"nonsense": 1}, "nonsense"),
        ({"region": "us-west-2"}, "region"),  # differs from the project's region
    ],
)
def test_only_provided_fields_are_validated_and_errors_name_the_field(
    world: World, intake: dict[str, Any], field: str
) -> None:
    pid = _project(world)
    r = _put(world, pid, {"intake": intake})
    assert r.status_code == 422
    assert field in [e["field"] for e in r.json()["detail"]]
    assert _get(world, pid).json()["updated_at"] is None  # nothing was saved


def test_same_region_is_accepted_and_stored_from_the_project(world: World) -> None:
    pid = _project(world)
    r = _put(world, pid, {"intake": {"region": "eu-west-1", "expected_users": 5}})
    assert r.status_code == 200
    assert r.json()["intake"]["region"] == "eu-west-1"


def test_dismissed_suggestions_are_stored_replaced_and_survive_intake_saves(
    world: World,
) -> None:
    pid = _project(world)
    r = _put(world, pid, {"dismissed_suggestions": ["network.az_count", "network.az_count"]})
    assert r.json()["dismissed_suggestions"] == ["network.az_count"]
    r = _put(world, pid, {"intake": {"expected_users": 5}})  # omitted: unchanged
    assert r.json()["dismissed_suggestions"] == ["network.az_count"]
    r = _put(world, pid, {"dismissed_suggestions": []})  # given: replaces
    assert r.json()["dismissed_suggestions"] == []
    assert _put(world, pid, {"dismissed_suggestions": ["Bad Id"]}).status_code == 422


def test_only_consultants_save(world: World) -> None:
    pid = _project(world)
    for role in (Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR):
        assert _put(world, pid, {"intake": {"expected_users": 5}}, role).status_code == 403
    assert world.client().put(f"/api/projects/{pid}/intake", json={}).status_code == 401


def test_unknown_project_is_404_and_body_rejects_extra_keys(world: World) -> None:
    assert _get(world, str(uuid.uuid4())).status_code == 404
    assert _put(world, _project(world), {"partner_id": str(uuid.uuid4())}).status_code == 422


def test_notes_are_stored_but_never_logged(
    world: World, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    pid = _project(world)
    with caplog.at_level(logging.DEBUG):
        r = _put(world, pid, {"intake": {"notes": NOTES}})
    assert r.json()["intake"]["notes"] == NOTES
    assert NOTES not in caplog.text
    captured = capsys.readouterr()
    assert NOTES not in captured.out + captured.err
    with world.engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM audit_events WHERE after_json::text LIKE :n"),
            {"n": f"%{NOTES}%"},
        ).scalar_one()
    assert n == 0
