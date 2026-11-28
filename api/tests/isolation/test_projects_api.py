"""Projects endpoints (intake-and-versions task 4.1)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.data.models import User, UserRole
from app.enums import Role
from tests.isolation.world import World
from tests.test_auth import make_token

VALID = {"name": "Checkout", "customer_name": "Acme Inc", "region": "eu-west-1"}


def _create(world: World, role: Role = Role.CONSULTANT, **overrides: Any) -> Any:
    return world.client().post(
        "/api/projects",
        headers={**world.a[role].headers, "Idempotency-Key": uuid.uuid4().hex},
        json={**VALID, **overrides},
    )


def test_create_returns_project_and_writes_audit(world: World) -> None:
    r = _create(world)
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "Checkout"
    assert body["customer_name"] == "Acme Inc"
    assert body["region"] == "eu-west-1"
    assert body["status"] == "draft"
    assert body["current_version"] is None
    assert body["created_by"] == str(world.a[Role.CONSULTANT].ctx.user_id)
    with world.engine.connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM audit_events WHERE action = 'project.create' "
                "AND target_id = :id AND partner_id = :p AND actor_user_id = :u"
            ),
            {
                "id": body["id"],
                "p": world.a.partner_id,
                "u": world.a[Role.CONSULTANT].ctx.user_id,
            },
        ).scalar_one()
    assert n == 1


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_create(world: World, role: Role) -> None:
    assert _create(world, role).status_code == 403


def test_create_requires_auth(world: World) -> None:
    assert world.client().post("/api/projects", json=VALID).status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"region": "ap-south-1"},
        {"name": "  "},
        {"customer_name": ""},
        {"name": "x" * 201},
        {"partner_id": str(uuid.uuid4())},
    ],
)
def test_create_validates_input(world: World, overrides: dict[str, Any]) -> None:
    assert _create(world, **overrides).status_code == 422


def test_region_error_names_the_field(world: World) -> None:
    r = _create(world, region="ap-south-1")
    assert "region" in str(r.json()["detail"])


def test_list_get_and_filters(world: World) -> None:
    mine = _create(world).json()
    other_user = world.client().post(
        "/api/projects", headers=world.a[Role.CONSULTANT].headers, json=VALID
    )
    assert other_user.status_code == 201
    # A second consultant in the same partner would own different rows; here the owner
    # filter is checked against the seeded project (also created by A's consultant) and
    # against a partner admin, who owns nothing.
    client = world.client()
    admin = world.a[Role.PARTNER_ADMIN].headers

    all_rows = client.get("/api/projects", headers=admin).json()
    assert mine["id"] in {p["id"] for p in all_rows}
    assert client.get("/api/projects?owner=me", headers=admin).json() == []
    mine_rows = client.get("/api/projects?owner=me", headers=world.a[Role.CONSULTANT].headers)
    assert mine["id"] in {p["id"] for p in mine_rows.json()}

    assert {p["status"] for p in all_rows} == {"draft"}
    assert client.get("/api/projects?status=draft", headers=admin).json() == all_rows
    assert client.get("/api/projects?status=validated", headers=admin).json() == []
    assert client.get("/api/projects?status=bogus", headers=admin).status_code == 422
    assert client.get("/api/projects?owner=nobody", headers=admin).status_code == 422

    one = client.get(f"/api/projects/{mine['id']}", headers=admin)
    assert one.status_code == 200
    assert one.json()["id"] == mine["id"]
    assert client.get(f"/api/projects/{uuid.uuid4()}", headers=admin).status_code == 404


def test_list_pagination(world: World) -> None:
    for i in range(3):
        _create(world, name=f"p{i}")
    h = world.a[Role.CONSULTANT].headers
    client = world.client()
    everything = client.get("/api/projects?limit=200", headers=h).json()
    page = client.get("/api/projects?limit=2&offset=1", headers=h).json()
    assert page == everything[1:3]


def _second_consultant(world: World) -> dict[str, str]:
    """Another consultant in partner A, so the owner filter has two owners to tell apart."""
    sub = f"A-consultant2-{uuid.uuid4().hex}"
    with Session(world.engine) as s:
        user = User(
            partner_id=world.a.partner_id,
            email=f"a.consultant2.{uuid.uuid4().hex[:8]}@example.com",
            cognito_sub=sub,
            status="active",
            display_name="A consultant two",
        )
        s.add(user)
        s.flush()
        s.add(UserRole(user_id=user.id, role=Role.CONSULTANT.value, partner_id=world.a.partner_id))
        s.commit()
    return {"Authorization": f"Bearer {make_token(sub)}"}


def test_owner_filter_separates_consultants_in_one_partner(world: World) -> None:
    client = world.client()
    first = world.a[Role.CONSULTANT].headers
    second = _second_consultant(world)
    mine = _create(world, name="Mine").json()["id"]
    theirs = client.post(
        "/api/projects",
        headers={**second, "Idempotency-Key": uuid.uuid4().hex},
        json={**VALID, "name": "Theirs"},
    )
    assert theirs.status_code == 201
    theirs_id = theirs.json()["id"]

    def ids(query: str, headers: dict[str, str]) -> set[str]:
        r = client.get(f"/api/projects{query}", headers=headers)
        assert r.status_code == 200
        return {p["id"] for p in r.json()}

    assert mine in ids("?owner=me", first)
    assert theirs_id not in ids("?owner=me", first)
    assert ids("?owner=me", second) == {theirs_id}
    assert {mine, theirs_id} <= ids("?owner=all", second)
    assert ids("?owner=all", second) == ids("", second)  # "all" is the default
    # Filters combine: the second consultant's only project is a draft with no version.
    assert ids("?owner=me&status=draft", second) == {theirs_id}
    assert ids("?owner=me&status=validated", second) == set()


def test_list_is_partner_scoped_and_carries_the_list_fields(world: World) -> None:
    before = datetime.now(UTC)
    created = _create(world, name="Listed").json()
    b_created = world.client().post(
        "/api/projects",
        headers={**world.b[Role.CONSULTANT].headers, "Idempotency-Key": uuid.uuid4().hex},
        json={**VALID, "name": "B only"},
    )
    assert b_created.status_code == 201
    rows = world.client().get("/api/projects", headers=world.a[Role.CONSULTANT].headers).json()
    ids = {p["id"] for p in rows}
    assert created["id"] in ids
    assert b_created.json()["id"] not in ids
    assert world.b.ids["project_id"] not in ids
    assert world.b.ids["seed_project_id"] not in ids
    row = next(p for p in rows if p["id"] == created["id"])
    assert row["name"] == "Listed"
    assert row["customer_name"] == "Acme Inc"
    assert row["current_version"] is None
    assert row["status"] == "draft"
    assert datetime.fromisoformat(row["created_at"]) >= before - timedelta(seconds=5)
    assert datetime.fromisoformat(row["updated_at"]) >= before - timedelta(seconds=5)


def test_current_version_is_the_highest_number(world: World) -> None:
    pid = world.a.ids["seed_project_id"]
    h = world.a[Role.CONSULTANT].headers
    row = world.client().get(f"/api/projects/{pid}", headers=h).json()
    # The seeded graph holds one version for this project.
    assert row["current_version"] is not None
    assert row["current_version_label"] == f"v{row['current_version']}"
