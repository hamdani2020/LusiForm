"""Parameter editing (intake-and-versions task 6.2) and the template schema endpoint."""

import copy
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from app.enums import Role
from tests.isolation.test_versions_api import _count, _cut, _project, templates  # noqa: F401
from tests.isolation.world import World

EDITED: dict[str, Any] = {
    "network": {"az_count": 1},
    "compute": {"task_size": "0.5vcpu-1gb", "min_tasks": 3, "max_tasks": 8},
}


def _put(world: World, pid: str, vid: str, parameters: Any, role: Role = Role.CONSULTANT) -> Any:
    return world.client().put(
        f"/api/projects/{pid}/versions/{vid}/parameters",
        headers=world.a[role].headers,
        json={"parameters": parameters},
    )


def _v1(world: World) -> tuple[str, dict[str, Any]]:
    pid = _project(world)
    return pid, _cut(world, pid).json()


def test_valid_change_creates_a_new_version_and_leaves_the_source_unchanged(world: World) -> None:
    pid, v1 = _v1(world)
    r = _put(world, pid, v1["id"], EDITED)
    assert r.status_code == 201, r.json()
    body = r.json()
    v2 = body["version"]
    assert (v2["number"], v2["label"]) == (2, "v2")
    assert v2["source_version_id"] == v1["id"]
    assert v2["template_version_id"] == v1["template_version_id"]
    assert v2["intake"] == v1["intake"]
    assert v2["parameters"] == EDITED
    assert v2["created_by"] == str(world.a[Role.CONSULTANT].ctx.user_id)

    changed = {c["parameter"]: (c["from"], c["to"]) for c in body["changed"]}
    assert changed == {
        "network.az_count": (2, 1),
        "compute.task_size": ("0.25vcpu-0.5gb", "0.5vcpu-1gb"),
        "compute.min_tasks": (2, 3),
        "compute.max_tasks": (4, 8),
    }

    h = world.a[Role.CONSULTANT].headers
    again = world.client().get(f"/api/projects/{pid}/versions/{v1['id']}", headers=h).json()
    assert again == v1


def test_edit_is_audited_without_values(world: World) -> None:
    pid, v1 = _v1(world)
    vid = _put(world, pid, v1["id"], EDITED).json()["version"]["id"]
    with world.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT after_json::text FROM audit_events WHERE action = 'version.create' "
                "AND target_id = :id AND partner_id = :p"
            ),
            {"id": vid, "p": world.a.partner_id},
        ).all()
    assert len(rows) == 1
    assert v1["id"] in rows[0][0]
    assert "SECRET-NOTES" not in rows[0][0]


def test_out_of_bounds_names_every_bad_parameter_and_creates_no_version(world: World) -> None:
    pid, v1 = _v1(world)
    bad = copy.deepcopy(EDITED)
    bad["network"]["az_count"] = 3
    bad["compute"]["min_tasks"] = 99
    r = _put(world, pid, v1["id"], bad)
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["detail"]}
    assert {"network.az_count", "compute.min_tasks"} <= fields
    assert _count(world, pid) == 1


def test_unknown_parameters_are_rejected(world: World) -> None:
    pid, v1 = _v1(world)
    extra = copy.deepcopy(EDITED)
    extra["compute"]["spot"] = 1
    extra["cdn"] = {"enabled": 1}
    r = _put(world, pid, v1["id"], extra)
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["detail"]}
    assert {"compute.spot", "cdn"} <= fields
    assert _count(world, pid) == 1


def test_incomplete_set_is_rejected(world: World) -> None:
    pid, v1 = _v1(world)
    r = _put(world, pid, v1["id"], {"network": {"az_count": 1}})
    assert r.status_code == 422
    assert _count(world, pid) == 1


def test_unchanged_parameters_create_no_version(world: World) -> None:
    pid, v1 = _v1(world)
    r = _put(world, pid, v1["id"], v1["parameters"])
    assert r.status_code == 422
    assert _count(world, pid) == 1


def test_extra_body_keys_are_rejected(world: World) -> None:
    pid, v1 = _v1(world)
    r = world.client().put(
        f"/api/projects/{pid}/versions/{v1['id']}/parameters",
        headers=world.a[Role.CONSULTANT].headers,
        json={"parameters": EDITED, "intake": {}},
    )
    assert r.status_code == 422
    assert _count(world, pid) == 1


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_edit_parameters(world: World, role: Role) -> None:
    pid, v1 = _v1(world)
    assert _put(world, pid, v1["id"], EDITED, role).status_code == 403
    assert _count(world, pid) == 1


def test_missing_version_is_not_found(world: World) -> None:
    pid, _ = _v1(world)
    assert _put(world, pid, str(uuid.uuid4()), EDITED).status_code == 404


def test_idempotent_retry_returns_the_same_version(world: World) -> None:
    pid, v1 = _v1(world)
    url = f"/api/projects/{pid}/versions/{v1['id']}/parameters"
    headers = {**world.a[Role.CONSULTANT].headers, "Idempotency-Key": "edit-1"}
    first = world.client().put(url, headers=headers, json={"parameters": EDITED})
    second = world.client().put(url, headers=headers, json={"parameters": EDITED})
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert _count(world, pid) == 2
    other = copy.deepcopy(EDITED)
    other["compute"]["max_tasks"] = 9
    mismatch = world.client().put(url, headers=headers, json={"parameters": other})
    assert mismatch.status_code == 422


def test_edit_keeps_the_source_versions_template(world: World) -> None:
    """A later, newer template does not change which schema validates an older version."""
    pid, v1 = _v1(world)
    r = _put(world, pid, v1["id"], EDITED)
    assert r.json()["version"]["template_version"] == v1["template_version"]


def test_current_schema_returns_the_newest_allowed_template(world: World) -> None:
    r = world.client().get(
        "/api/templates/startup/current/schema", headers=world.a[Role.CONSULTANT].headers
    )
    assert r.status_code == 200
    body = r.json()
    assert body["template_version"] == "99.1.0"  # local environment allows the newer draft
    assert "compute" in body["schema"]["properties"]


def test_current_schema_requires_sign_in(world: World) -> None:
    assert world.client().get("/api/templates/startup/current/schema").status_code in (401, 403)
