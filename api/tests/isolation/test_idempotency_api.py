"""Idempotency of write routes (intake-and-versions task 4.3, Requirements 4.4, 8.3)."""

import logging
import threading
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from app.enums import Role
from tests.isolation.world import World

VALID = {"name": "Checkout", "customer_name": "Acme Inc", "region": "eu-west-1"}


def _post(world: World, key: str | None, body: dict[str, Any] | None = None, **kw: Any) -> Any:
    headers = {**world.a[Role.CONSULTANT].headers}
    if key is not None:
        headers["Idempotency-Key"] = key
    return world.client().post("/api/projects", headers=headers, json=body or VALID, **kw)


def _count_projects(world: World, name: str) -> int:
    with world.engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM projects WHERE partner_id = :p AND name = :n"),
                {"p": world.a.partner_id, "n": name},
            ).scalar_one()
        )


def test_same_key_same_request_replays_without_reexecuting(world: World) -> None:
    key = uuid.uuid4().hex
    body = {**VALID, "name": "Replay me"}
    first = _post(world, key, body)
    second = _post(world, key, body)
    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()
    assert "idempotent-replayed" not in first.headers
    assert second.headers["Idempotent-Replayed"] == "true"
    assert _count_projects(world, "Replay me") == 1
    with world.engine.connect() as conn:
        audits = conn.execute(
            text(
                "SELECT count(*) FROM audit_events "
                "WHERE action = 'project.create' AND target_id = :i"
            ),
            {"i": first.json()["id"]},
        ).scalar_one()
    assert audits == 1


def test_same_key_different_request_is_422_and_leaks_nothing(world: World) -> None:
    key = uuid.uuid4().hex
    assert _post(world, key, {**VALID, "name": "One"}).status_code == 201
    r = _post(world, key, {**VALID, "name": "Two secret"})
    assert r.status_code == 422
    assert "Two secret" not in r.text and key not in r.text
    assert _count_projects(world, "Two secret") == 0


def test_no_key_executes_every_time(world: World) -> None:
    body = {**VALID, "name": "No key"}
    assert _post(world, None, body).status_code == 201
    assert _post(world, None, body).status_code == 201
    assert _count_projects(world, "No key") == 2


def test_failed_write_is_not_stored_so_retry_reexecutes(world: World) -> None:
    key = uuid.uuid4().hex
    headers = {**world.a[Role.PARTNER_ADMIN].headers, "Idempotency-Key": key}
    denied = world.client().post("/api/projects", headers=headers, json=VALID)
    assert denied.status_code == 403
    with world.engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM idempotency_keys WHERE key = :k"), {"k": key}
        ).scalar_one()
    assert n == 0


@pytest.mark.parametrize("key", ["", "   ", "k" * 256])
def test_bad_key_is_422(world: World, key: str) -> None:
    assert _post(world, key).status_code == 422


def test_key_is_scoped_per_partner(world: World) -> None:
    key = uuid.uuid4().hex
    body = {**VALID, "name": "Scoped"}
    a = _post(world, key, body)
    b = world.client().post(
        "/api/projects",
        headers={**world.b[Role.CONSULTANT].headers, "Idempotency-Key": key},
        json=body,
    )
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] != b.json()["id"]
    assert "idempotent-replayed" not in b.headers


def test_intake_put_replays_and_detects_changed_body(world: World) -> None:
    pid = world.a.ids["seed_project_id"]
    url = f"/api/projects/{pid}/intake"
    key = uuid.uuid4().hex
    headers = {**world.a[Role.CONSULTANT].headers, "Idempotency-Key": key}
    body = {"intake": {"notes": "first"}}
    first = world.client().put(url, headers=headers, json=body)
    assert first.status_code == 200
    # A different save in between would change the draft; the replay still returns the original.
    other = world.client().put(
        url,
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
        json={"intake": {"notes": "second"}},
    )
    assert other.status_code == 200
    replay = world.client().put(url, headers=headers, json=body)
    assert replay.status_code == 200
    assert replay.json() == first.json()
    changed = world.client().put(url, headers=headers, json={"intake": {"notes": "third"}})
    assert changed.status_code == 422
    assert "third" not in changed.text


def test_same_key_on_another_project_is_a_different_request(world: World) -> None:
    pid = world.a.ids["seed_project_id"]
    other = _post(world, uuid.uuid4().hex, {**VALID, "name": "Other"}).json()["id"]
    key = uuid.uuid4().hex
    headers = {**world.a[Role.CONSULTANT].headers, "Idempotency-Key": key}
    body: dict[str, Any] = {"intake": {}}
    first = world.client().put(f"/api/projects/{pid}/intake", headers=headers, json=body)
    assert first.status_code == 200
    r = world.client().put(f"/api/projects/{other}/intake", headers=headers, json=body)
    assert r.status_code == 422


def test_replay_does_not_log_the_body(world: World, caplog: pytest.LogCaptureFixture) -> None:
    key = uuid.uuid4().hex
    body = {**VALID, "name": "LogCanary-9f3"}
    with caplog.at_level(logging.DEBUG):
        _post(world, key, body)
        _post(world, key, body)
        _post(world, key, {**body, "name": "LogCanary-other"})
    assert "LogCanary" not in caplog.text


def test_concurrent_first_use_creates_one_resource(world: World) -> None:
    key = uuid.uuid4().hex
    body = {**VALID, "name": "Racing"}
    results: list[Any] = []

    def go() -> None:
        results.append(_post(world, key, body))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.status_code for r in results] == [201] * 4
    assert len({r.json()["id"] for r in results}) == 1
    assert _count_projects(world, "Racing") == 1


def test_expired_key_is_not_replayed_and_reexecutes(world: World) -> None:
    key = uuid.uuid4().hex
    body = {**VALID, "name": "Expired key"}
    first = _post(world, key, body)
    assert first.status_code == 201
    with world.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE idempotency_keys SET expires_at = now() - interval '1 minute' "
                "WHERE partner_id = :p AND key = :k"
            ),
            {"p": world.a.partner_id, "k": key},
        )
    # Even a different body is not a mismatch: the expired record no longer exists.
    again = _post(world, key, body)
    assert again.status_code == 201
    assert "idempotent-replayed" not in again.headers
    assert again.json()["id"] != first.json()["id"]
    assert _count_projects(world, "Expired key") == 2
    # The new record is live, so a further retry replays it.
    third = _post(world, key, body)
    assert third.headers["Idempotent-Replayed"] == "true"
    assert third.json() == again.json()
