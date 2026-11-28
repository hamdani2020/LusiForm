"""Read versions (intake-and-versions task 5.2)."""

import uuid

from app.enums import Role
from tests.isolation.test_versions_api import _cut, _project, templates  # noqa: F401
from tests.isolation.world import World


def test_list_is_newest_first_and_open_returns_stored_values(world: World) -> None:
    pid = _project(world)
    first = _cut(world, pid).json()
    second = _cut(world, pid).json()
    client = world.client()
    h = world.a[Role.CONSULTANT].headers

    listed = client.get(f"/api/projects/{pid}/versions", headers=h)
    assert listed.status_code == 200
    rows = listed.json()
    assert [r["label"] for r in rows] == ["v2", "v1"]
    assert rows[0]["template_version"] == "99.1.0"
    assert rows[0]["status"] == "draft"
    assert rows[0]["created_by"] == str(world.a[Role.CONSULTANT].ctx.user_id)
    assert rows[0]["created_by_name"].endswith("consultant")  # the display name
    assert "intake" not in rows[0]

    opened = client.get(f"/api/projects/{pid}/versions/{first['id']}", headers=h)
    assert opened.status_code == 200
    assert opened.json() == first  # exactly as stored, as returned at creation
    assert second["id"] != first["id"]


def test_version_of_another_project_is_not_found(world: World) -> None:
    pid = _project(world)
    other = _project(world)
    vid = _cut(world, other).json()["id"]
    h = world.a[Role.CONSULTANT].headers
    assert world.client().get(f"/api/projects/{pid}/versions/{vid}", headers=h).status_code == 404
    missing = f"/api/projects/{pid}/versions/{uuid.uuid4()}"
    assert world.client().get(missing, headers=h).status_code == 404
