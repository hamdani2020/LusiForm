"""Cut a version (intake-and-versions task 5.1)."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import ApiSettings, get_settings
from app.data.models import TemplateVersion
from app.enums import Role
from tests.isolation.world import World
from tests.test_suggestions import SCHEMA

COMPLETE = {
    "workload_type": "saas_web_app_api",
    "expected_users": 500,
    "requests_per_day": 200_000,
    "peak_multiplier": 3.0,
    "availability_target": "99.9",
    "data_sensitivity": "internal",
    "budget_ceiling_usd": 800.0,
    "notes": "SECRET-NOTES-7a1e do not log",
}


@pytest.fixture(autouse=True)
def templates(world: World) -> None:
    """A published and a newer draft `startup` template, above any seeded version."""
    with Session(world.engine) as s:
        s.add_all(
            [
                TemplateVersion(
                    template_id="startup", version="99.0.0", schema_json=SCHEMA, status="published"
                ),
                TemplateVersion(
                    template_id="startup", version="99.1.0", schema_json=SCHEMA, status="draft"
                ),
            ]
        )
        s.commit()


def _project(world: World, draft: dict[str, Any] | None = COMPLETE, **save: Any) -> str:
    client = world.client()
    h = world.a[Role.CONSULTANT].headers
    r = client.post(
        "/api/projects",
        headers=h,
        json={"name": "Checkout", "customer_name": "Acme", "region": "eu-west-1"},
    )
    pid = str(r.json()["id"])
    if draft is not None:
        saved = client.put(f"/api/projects/{pid}/intake", headers=h, json={"intake": draft, **save})
        assert saved.status_code == 200, saved.json()
    return pid


def _cut(
    world: World,
    pid: str,
    role: Role = Role.CONSULTANT,
    key: str | None = None,
    app: FastAPI | None = None,
) -> Any:
    headers = {**world.a[role].headers}
    if key:
        headers["Idempotency-Key"] = key
    return world.client(app).post(f"/api/projects/{pid}/versions", headers=headers)


def _count(world: World, pid: str) -> int:
    with world.engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM project_versions WHERE project_id = :p"), {"p": pid}
            ).scalar_one()
        )


def test_cut_creates_v1_with_derived_parameters_and_audit(world: World) -> None:
    pid = _project(world)
    r = _cut(world, pid)
    assert r.status_code == 201, r.json()
    body = r.json()
    assert (body["number"], body["label"]) == (1, "v1")
    assert body["template_version"] == "99.1.0"  # local environment allows the newer draft
    assert body["source_version_id"] is None
    assert body["created_by"] == str(world.a[Role.CONSULTANT].ctx.user_id)
    assert body["parameters"]["network"]["az_count"] == 2  # 99.9% -> two AZs
    assert body["intake"]["region"] == "eu-west-1"
    assert body["intake"]["notes"] == COMPLETE["notes"]

    with world.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT after_json::text FROM audit_events WHERE action = 'version.create' "
                "AND target_id = :id AND partner_id = :p AND actor_user_id = :u"
            ),
            {
                "id": body["id"],
                "p": world.a.partner_id,
                "u": world.a[Role.CONSULTANT].ctx.user_id,
            },
        ).all()
    assert len(rows) == 1
    assert "SECRET-NOTES" not in rows[0][0]


def test_numbers_increase_and_versions_are_not_overwritten(world: World) -> None:
    pid = _project(world)
    first = _cut(world, pid).json()
    second = _cut(world, pid).json()
    assert (first["number"], second["number"]) == (1, 2)
    assert first["id"] != second["id"]
    assert first["intake"] == second["intake"]


def test_incomplete_intake_is_refused_naming_each_missing_field(world: World) -> None:
    pid = _project(world, {"expected_users": 10})
    r = _cut(world, pid)
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["detail"]}
    assert {"workload_type", "requests_per_day", "availability_target"} <= fields
    assert "region" not in fields  # always the project's
    assert _count(world, pid) == 0


def test_no_draft_is_refused(world: World) -> None:
    pid = _project(world, None)
    assert _cut(world, pid).status_code == 422
    assert _count(world, pid) == 0


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_cut_versions(world: World, role: Role) -> None:
    pid = _project(world)
    assert _cut(world, pid, role).status_code == 403
    assert _count(world, pid) == 0


def test_idempotent_retry_returns_the_original_and_creates_one_version(world: World) -> None:
    pid = _project(world)
    key = uuid.uuid4().hex
    first = _cut(world, pid, key=key)
    again = _cut(world, pid, key=key)
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert _count(world, pid) == 1


def test_dismissed_suggestion_keeps_the_template_default(world: World) -> None:
    pid = _project(world, dismissed_suggestions=["network.az_count"])
    assert _cut(world, pid).json()["parameters"]["network"]["az_count"] == 1


@pytest.mark.parametrize(
    ("environment", "expected"), [("local", "99.1.0"), ("staging", "99.0.0"), ("prod", "99.0.0")]
)
def test_template_version_depends_on_the_environment(
    world: World, environment: str, expected: str
) -> None:
    pid = _project(world)
    app = world.app
    app.dependency_overrides[get_settings] = lambda: ApiSettings(environment=environment)  # type: ignore[arg-type]
    r = _cut(world, pid, app=app)
    assert r.status_code == 201, r.json()
    assert r.json()["template_version"] == expected


def test_no_usable_template_is_a_conflict(world: World) -> None:
    pid = _project(world)
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE template_versions SET status = 'retired'"))
    r = _cut(world, pid)
    assert r.status_code == 409
    assert _count(world, pid) == 0


def test_concurrent_cuts_get_unique_sequential_numbers(world: World) -> None:
    pid = _project(world)

    def go(_: int) -> int:
        r = _cut(world, pid)
        assert r.status_code == 201, r.json()
        return int(r.json()["number"])

    with ThreadPoolExecutor(max_workers=5) as pool:
        numbers = sorted(pool.map(go, range(5)))
    assert numbers == [1, 2, 3, 4, 5]
