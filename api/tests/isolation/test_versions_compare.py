"""Compare two versions (intake-and-versions task 5.3, Requirement 6.3)."""

from typing import Any

from app.enums import Role
from app.routers.versions import diff_fields
from tests.isolation.test_versions_api import COMPLETE, _cut, _project, templates  # noqa: F401
from tests.isolation.world import World


def test_diff_fields_reports_changed_added_and_removed_with_old_and_new() -> None:
    old = {"a": 1, "g": {"x": 1, "y": 2}, "gone": True}
    new = {"a": 1, "g": {"x": 1, "y": 3}, "added": "v"}
    got = [(c.field, c.old, c.new) for c in diff_fields(old, new)]
    assert got == [("added", None, "v"), ("g.y", 2, 3), ("gone", True, None)]
    assert diff_fields(old, old) == []


def _compare(world: World, pid: str, a: str, b: str, role: Role = Role.CONSULTANT) -> Any:
    return world.client().get(
        f"/api/projects/{pid}/versions/compare",
        params={"a": a, "b": b},
        headers=world.a[role].headers,
    )


def test_compare_returns_differing_intake_and_parameter_fields(world: World) -> None:
    pid = _project(world)
    v1 = _cut(world, pid).json()
    h = world.a[Role.CONSULTANT].headers
    changed = {**COMPLETE, "expected_users": 900, "availability_target": "99.5"}
    saved = world.client().put(f"/api/projects/{pid}/intake", headers=h, json={"intake": changed})
    assert saved.status_code == 200
    v2 = _cut(world, pid).json()

    r = _compare(world, pid, v1["id"], v2["id"])
    assert r.status_code == 200, r.json()
    body = r.json()
    assert (body["a"]["label"], body["b"]["label"]) == ("v1", "v2")
    intake = {c["field"]: (c["old"], c["new"]) for c in body["intake"]}
    assert intake["expected_users"] == (500, 900)
    assert intake["availability_target"] == ("99.9", "99.5")
    assert "notes" not in intake
    assert {c["field"] for c in body["parameters"]} == {"network.az_count"}

    same = _compare(world, pid, v1["id"], v1["id"]).json()
    assert same["intake"] == [] and same["parameters"] == []


def test_compare_other_project_version_is_not_found_like_a_missing_one(world: World) -> None:
    p1, p2 = _project(world), _project(world)
    v1 = _cut(world, p1).json()
    v2 = _cut(world, p2).json()
    other = _compare(world, p1, v1["id"], v2["id"])
    missing = _compare(world, p1, v1["id"], "00000000-0000-4000-8000-000000000000")
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
