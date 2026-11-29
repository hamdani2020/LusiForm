"""Generation jobs: outbox, publisher, request endpoint, result consumer (tasks 4.1 to 4.6)."""

import json
import uuid
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from lusiform_common.messages import (
    GenerateJob,
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    StoredObject,
    artifact_prefix,
)
from sqlalchemy import text

from app import generation as generation_module
from app.enums import Role
from app.outbox import OutboxPublisher
from app.results import UNEXPECTED_RESULT, Applied, ResultConsumer, apply_result
from tests.isolation.test_versions_api import COMPLETE, _cut, _project, templates  # noqa: F401
from tests.isolation.test_versions_parameters import EDITED, _put
from tests.isolation.world import World

SHA = "a" * 64
OTHER_SHA = "b" * 64


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.failures: list[Exception] = []
        self.batches: list[list[dict[str, Any]]] = []
        self.deleted: list[str] = []

    def send_message(self, **kwargs: Any) -> None:
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append(kwargs)

    def receive_message(self, **kwargs: Any) -> dict[str, Any]:
        return {"Messages": self.batches.pop(0)} if self.batches else {}

    def delete_message(self, **kwargs: Any) -> None:
        self.deleted.append(kwargs["ReceiptHandle"])


def rows(world: World, sql: str, **params: Any) -> list[Any]:
    with world.engine.connect() as conn:
        return list(conn.execute(text(sql), params).all())


def one_version(world: World) -> tuple[str, dict[str, Any]]:
    pid = _project(world)
    return pid, _cut(world, pid).json()


def job_of(world: World, version_id: str) -> Any:
    found = rows(
        world,
        "SELECT id, status, error, started_at, finished_at FROM generation_jobs "
        "WHERE project_version_id = :v AND kind = 'generate' ORDER BY created_at DESC",
        v=version_id,
    )
    return found[0]


def succeeded_for(world: World, version: dict[str, Any], job_id: Any, **keys: str) -> Any:
    prefix = artifact_prefix(
        world.a.partner_id, uuid.UUID(version["project_id"]), version["number"]
    )
    return GenerationSucceeded(
        job_id=job_id,
        graph=StoredObject(key=keys.get("graph", f"{prefix}graph.json"), sha256=SHA),
        manifest=StoredObject(key=keys.get("manifest", f"{prefix}manifest.json"), sha256=SHA),
        terraform=StoredObject(key=keys.get("terraform", f"{prefix}terraform/"), sha256=OTHER_SHA),
        file_count=27,
    )


def count(world: World, table: str, where: str = "true", **params: Any) -> int:
    return int(rows(world, f"SELECT count(*) FROM {table} WHERE {where}", **params)[0][0])  # noqa: S608


# --- 4.1 enqueue through the outbox ---


def test_cutting_a_version_creates_a_queued_job_and_one_outbox_message(world: World) -> None:
    _, version = one_version(world)
    job = job_of(world, version["id"])
    assert job.status == "queued"
    waiting = rows(
        world,
        "SELECT queue, payload_json, published_at FROM outbox WHERE partner_id = :p",
        p=world.a.partner_id,
    )
    assert len(waiting) == 1
    queue, payload, published_at = waiting[0]
    assert (queue, published_at) == ("jobs", None)
    message = GenerateJob.model_validate(payload)
    assert message.job_id == job.id
    assert message.version_id == uuid.UUID(version["id"])
    assert message.version_number == 1
    assert message.template == "startup"
    assert message.template_version == "99.1.0"
    assert message.region == "eu-west-1"
    assert message.parameters == version["parameters"]
    assert message.partner_id == world.a.partner_id
    assert message.display.project_name == "Checkout"
    assert message.display.customer_name == "Acme"


def test_the_payload_never_carries_notes_or_secrets(world: World) -> None:
    one_version(world)
    (payload,) = rows(world, "SELECT payload_json::text FROM outbox")[0]
    assert COMPLETE["notes"] not in payload
    assert "SECRET-NOTES" not in payload
    for forbidden in ("notes", "intake", "password", "secret", "token"):
        assert forbidden not in json.loads(payload)
    assert set(json.loads(payload)) == set(GenerateJob.model_fields)


def test_the_job_and_message_exist_if_and_only_if_the_version_does(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("simulated crash while enqueuing")

    monkeypatch.setattr("app.routers.versions.enqueue_generation", boom)
    pid = _project(world)
    assert _cut(world, pid).status_code == 500  # the whole request failed
    assert count(world, "project_versions", "project_id = :p", p=pid) == 0
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id IN (SELECT id FROM project_versions WHERE project_id = :p)",
            p=pid,
        )
        == 0
    )
    assert count(world, "outbox", "partner_id = :p", p=world.a.partner_id) == 0


def test_a_parameter_edit_enqueues_its_own_job(world: World) -> None:
    pid, v1 = one_version(world)
    v2 = _put(world, pid, v1["id"], EDITED).json()["version"]
    assert job_of(world, v2["id"]).id != job_of(world, v1["id"]).id
    assert count(world, "outbox", "partner_id = :p", p=world.a.partner_id) == 2


def test_the_audit_row_for_a_requested_job_names_ids_only(world: World) -> None:
    _, version = one_version(world)
    (after,) = rows(
        world,
        "SELECT after_json::text FROM audit_events WHERE action = 'generation.requested' "
        "AND partner_id = :p",
        p=world.a.partner_id,
    )[0]
    assert version["id"] in after
    assert "SECRET-NOTES" not in after


# --- the publisher ---


def publisher(world: World, sqs: FakeSqs) -> OutboxPublisher:
    return OutboxPublisher(world.db, sqs, {"jobs": "http://q/jobs"})


def test_a_message_survives_a_crash_between_commit_and_publish(world: World) -> None:
    _, version = one_version(world)  # committed; nothing published: "the API died here"
    sqs = FakeSqs()
    assert (
        count(world, "outbox", "published_at IS NULL AND partner_id = :p", p=world.a.partner_id)
        == 1
    )

    assert publisher(world, sqs).publish_once() == 1  # a restarted API publishes it
    assert len(sqs.sent) == 1
    assert sqs.sent[0]["QueueUrl"] == "http://q/jobs"
    body = GenerateJob.model_validate_json(sqs.sent[0]["MessageBody"])
    assert body.version_id == uuid.UUID(version["id"])
    assert (
        count(world, "outbox", "published_at IS NULL AND partner_id = :p", p=world.a.partner_id)
        == 0
    )


def test_a_published_message_is_not_sent_again(world: World) -> None:
    one_version(world)
    sqs = FakeSqs()
    p = publisher(world, sqs)
    assert p.publish_once() == 1
    assert p.publish_once() == 0
    assert len(sqs.sent) == 1


def test_a_failed_send_keeps_the_message_and_records_only_the_error_class(world: World) -> None:
    one_version(world)
    sqs = FakeSqs()
    sqs.failures.append(EndpointConnectionError(endpoint_url="http://q"))
    p = publisher(world, sqs)
    assert p.publish_once() == 0
    (attempts, last_error, published_at) = rows(
        world,
        "SELECT attempts, last_error, published_at FROM outbox WHERE partner_id = :p",
        p=world.a.partner_id,
    )[0]
    assert (attempts, last_error, published_at) == (1, "EndpointConnectionError", None)

    assert p.publish_once() == 1  # next pass succeeds
    assert rows(
        world, "SELECT last_error FROM outbox WHERE partner_id = :p", p=world.a.partner_id
    ) == [(None,)]


def test_an_unknown_queue_is_recorded_not_sent(world: World) -> None:
    with world.db.tenant(world.a[Role.CONSULTANT].ctx) as repos:
        repos.outbox.add_message("nowhere", {"x": 1})
    sqs = FakeSqs()
    assert publisher(world, sqs).publish_once() == 0
    assert sqs.sent == []
    assert rows(world, "SELECT last_error FROM outbox WHERE queue = 'nowhere'") == [
        ("unknown_queue",)
    ]


def test_publisher_sends_the_messages_of_every_partner(world: World) -> None:
    one_version(world)
    pid_b = _project_b(world)
    sqs = FakeSqs()
    assert publisher(world, sqs).publish_once() == 2
    partners = {json.loads(m["MessageBody"])["partner_id"] for m in sqs.sent}
    assert partners == {str(world.a.partner_id), str(world.b.partner_id)}
    assert pid_b


def _project_b(world: World) -> str:
    client = world.client()
    h = world.b[Role.CONSULTANT].headers
    r = client.post(
        "/api/projects", headers=h, json={"name": "B", "customer_name": "B", "region": "eu-west-1"}
    )
    pid = str(r.json()["id"])
    client.put(f"/api/projects/{pid}/intake", headers=h, json={"intake": COMPLETE})
    assert client.post(f"/api/projects/{pid}/versions", headers=h).status_code == 201
    return pid


# --- 4.2 the generate endpoint and job status ---


def generate(
    world: World, pid: str, vid: str, role: Role = Role.CONSULTANT, key: str | None = None
) -> Any:
    headers = {**world.a[role].headers}
    if key:
        headers["Idempotency-Key"] = key
    return world.client().post(f"/api/projects/{pid}/versions/{vid}/generate", headers=headers)


def test_requesting_generation_returns_the_existing_job_without_a_duplicate(world: World) -> None:
    pid, version = one_version(world)
    first = generate(world, pid, version["id"])
    second = generate(world, pid, version["id"])
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"] == str(job_of(world, version["id"]).id)
    assert first.json()["status"] == "queued"
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'generate'",
            v=version["id"],
        )
        == 1
    )
    assert count(world, "outbox", "partner_id = :p", p=world.a.partner_id) == 1


def test_a_running_or_succeeded_job_is_returned_too(world: World) -> None:
    pid, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    apply_result(world.db, GenerationStarted(job_id=job_id))
    assert generate(world, pid, version["id"]).json()["status"] == "running"
    apply_result(world.db, succeeded_for(world, version, job_id))
    again = generate(world, pid, version["id"]).json()
    assert (again["id"], again["status"]) == (str(job_id), "succeeded")
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'generate'",
            v=version["id"],
        )
        == 1
    )


def test_only_a_failed_job_is_replaced_by_a_new_one(world: World) -> None:
    pid, version = one_version(world)
    first_id = job_of(world, version["id"]).id
    apply_result(
        world.db, GenerationFailed(job_id=first_id, code="render_failed", message="It failed.")
    )
    new = generate(world, pid, version["id"]).json()
    assert new["id"] != str(first_id)
    assert new["status"] == "queued"
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'generate'",
            v=version["id"],
        )
        == 2
    )
    assert count(world, "outbox", "partner_id = :p", p=world.a.partner_id) == 2
    # And while that one is queued, a further request returns it.
    assert generate(world, pid, version["id"]).json()["id"] == new["id"]


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_request_generation(world: World, role: Role) -> None:
    pid, version = one_version(world)
    assert generate(world, pid, version["id"], role).status_code == 403


def test_the_generate_request_is_idempotent_by_key(world: World) -> None:
    pid, version = one_version(world)
    apply_result(
        world.db,
        GenerationFailed(
            job_id=job_of(world, version["id"]).id, code="render_failed", message="It failed."
        ),
    )
    a = generate(world, pid, version["id"], key="gen-1")
    b = generate(world, pid, version["id"], key="gen-1")
    assert a.json() == b.json()
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'generate'",
            v=version["id"],
        )
        == 2
    )


def test_job_status_and_a_safe_error(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    h = world.a[Role.CONSULTANT].headers
    got = world.client().get(f"/api/jobs/{job_id}", headers=h).json()
    assert got["status"] == "queued" and got["error"] is None

    apply_result(
        world.db,
        GenerationFailed(job_id=job_id, code="invalid_parameters", message="Parameters rejected."),
    )
    got = world.client().get(f"/api/jobs/{job_id}", headers=h).json()
    assert got["status"] == "failed"
    assert got["error"] == "Parameters rejected."
    assert got["finished_at"] is not None
    assert set(got) == {
        "id",
        "version_id",
        "status",
        "error",
        "created_at",
        "started_at",
        "finished_at",
    }


def test_an_unknown_job_is_404(world: World) -> None:
    r = world.client().get(f"/api/jobs/{uuid.uuid4()}", headers=world.a[Role.CONSULTANT].headers)
    assert r.status_code == 404


def test_the_latest_job_of_a_version_can_be_read_without_starting_one(world: World) -> None:
    pid, version = one_version(world)
    h = world.a[Role.CONSULTANT].headers
    url = f"/api/projects/{pid}/versions/{version['id']}/generation"
    first = world.client().get(url, headers=h)
    assert first.status_code == 200
    assert first.json()["status"] == "queued"
    assert first.json()["id"] == str(job_of(world, version["id"]).id)

    apply_result(
        world.db,
        GenerationFailed(job_id=job_of(world, version["id"]).id, code="x", message="Failed."),
    )
    failed = world.client().get(url, headers=h).json()
    assert (failed["status"], failed["error"]) == ("failed", "Failed.")
    assert (
        count(
            world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'generate'",
            v=version["id"],
        )
        == 1
    )  # a read

    new = generate(world, pid, version["id"]).json()
    assert world.client().get(url, headers=h).json()["id"] == new["id"]  # the newest job


def test_a_version_that_never_had_a_job_has_no_generation(world: World) -> None:
    pid, version = one_version(world)
    with world.engine.begin() as conn:
        conn.execute(
            text("DELETE FROM generation_jobs WHERE project_version_id = :v"), {"v": version["id"]}
        )
    r = world.client().get(
        f"/api/projects/{pid}/versions/{version['id']}/generation",
        headers=world.a[Role.CONSULTANT].headers,
    )
    assert r.status_code == 404


# --- 4.5 the result consumer ---


def test_started_marks_the_job_running_and_audits_without_an_actor(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    assert apply_result(world.db, GenerationStarted(job_id=job_id)) is Applied.APPLIED
    job = job_of(world, version["id"])
    assert job.status == "running" and job.started_at is not None
    audit = rows(
        world,
        "SELECT actor_user_id FROM audit_events WHERE action = 'generation.started' "
        "AND target_id = :t",
        t=job_id,
    )
    assert audit == [(None,)]


def test_success_records_graph_artifacts_and_audit_and_calls_the_hook(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    seen: list[tuple[uuid.UUID, int]] = []

    def hook(repos: Any, v: Any) -> None:
        # Inside the same transaction: the job is already marked succeeded.
        assert repos.generation_jobs.get(job_id).status == "succeeded"
        seen.append((v.id, v.number))

    result = succeeded_for(world, version, job_id)
    assert apply_result(world.db, result, on_succeeded=hook) is Applied.APPLIED

    assert job_of(world, version["id"]).status == "succeeded"
    assert seen == [(uuid.UUID(version["id"]), 1)]
    graph = rows(
        world,
        "SELECT graph_json_s3_key, sha256 FROM architecture_graphs WHERE project_version_id = :v",
        v=version["id"],
    )
    assert graph == [(result.graph.key, SHA)]
    artifacts = rows(
        world,
        "SELECT kind, s3_key, sha256 FROM artifacts WHERE project_version_id = :v ORDER BY kind",
        v=version["id"],
    )
    assert artifacts == [
        ("manifest", result.manifest.key, SHA),
        ("terraform", result.terraform.key, OTHER_SHA),
    ]
    assert all(row[1].startswith(f"{world.a.partner_id}/") for row in artifacts)
    assert (
        count(world, "audit_events", "action = 'generation.succeeded' AND target_id = :t", t=job_id)
        == 1
    )


def test_a_redelivered_result_is_harmless(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    calls: list[int] = []
    result = succeeded_for(world, version, job_id)
    first = apply_result(world.db, result, on_succeeded=lambda r, v: calls.append(1))
    again = apply_result(world.db, result, on_succeeded=lambda r, v: calls.append(1))
    assert (first, again) == (Applied.APPLIED, Applied.DUPLICATE)
    assert calls == [1]  # the hook runs once
    assert count(world, "artifacts", "project_version_id = :v", v=version["id"]) == 2
    assert count(world, "architecture_graphs", "project_version_id = :v", v=version["id"]) == 1
    assert (
        count(world, "audit_events", "action = 'generation.succeeded' AND target_id = :t", t=job_id)
        == 1
    )


def test_a_late_started_or_failed_result_cannot_undo_a_finished_job(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    apply_result(world.db, succeeded_for(world, version, job_id))
    assert apply_result(world.db, GenerationStarted(job_id=job_id)) is Applied.DUPLICATE
    late_failure = GenerationFailed(job_id=job_id, code="storage_unavailable", message="Late.")
    assert apply_result(world.db, late_failure) is Applied.DUPLICATE
    assert job_of(world, version["id"]).status == "succeeded"
    assert (
        count(world, "audit_events", "action = 'generation.failed' AND target_id = :t", t=job_id)
        == 0
    )


def test_failure_stores_the_safe_message_and_audits_the_code(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    msg = GenerationFailed(job_id=job_id, code="storage_unavailable", message="Storage was down.")
    assert apply_result(world.db, msg) is Applied.APPLIED
    assert job_of(world, version["id"]).error == "Storage was down."
    (after,) = rows(
        world, "SELECT after_json::text FROM audit_events WHERE action = 'generation.failed'"
    )[0]
    assert "storage_unavailable" in after


@pytest.mark.parametrize(
    "bad_key",
    [
        "graph",
        "manifest",
        "terraform",
    ],
)
def test_keys_outside_the_jobs_own_prefix_are_refused(world: World, bad_key: str) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    other_partner = f"{world.b.partner_id}/{uuid.uuid4()}/v1/"
    wrong = {
        "graph": f"{other_partner}graph.json",
        "manifest": f"{other_partner}manifest.json",
        "terraform": f"{other_partner}terraform/",
    }
    result = succeeded_for(world, version, job_id, **{bad_key: wrong[bad_key]})
    assert apply_result(world.db, result) is Applied.APPLIED  # applied as a failure
    job = job_of(world, version["id"])
    assert job.status == "failed"
    assert job.error == UNEXPECTED_RESULT
    assert count(world, "artifacts", "project_version_id = :v", v=version["id"]) == 0
    assert count(world, "architecture_graphs", "project_version_id = :v", v=version["id"]) == 0


def test_the_partner_comes_from_the_database_not_from_the_message(world: World) -> None:
    """A result cannot make the API write into another partner's data: it carries no partner."""
    assert "partner_id" not in GenerationSucceeded.model_fields
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    apply_result(world.db, succeeded_for(world, version, job_id))
    owners = rows(
        world,
        "SELECT DISTINCT partner_id FROM artifacts WHERE project_version_id = :v",
        v=version["id"],
    )
    assert owners == [(world.a.partner_id,)]
    assert (
        count(world, "artifacts", "partner_id = :p", p=world.b.partner_id) == 1
    )  # B's own seed row


def test_an_unknown_job_is_reported_and_changes_nothing(world: World) -> None:
    assert apply_result(world.db, GenerationStarted(job_id=uuid.uuid4())) is Applied.UNKNOWN_JOB


def test_a_different_graph_for_the_same_version_fails_the_job_and_stores_nothing(
    world: World,
) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    with world.db.tenant(world.a[Role.CONSULTANT].ctx) as repos:  # a graph is already stored
        repos.architecture_graphs.record(uuid.UUID(version["id"]), "k", OTHER_SHA)
    queue = FakeSqs()
    consumer = ResultConsumer(world.db, queue, "http://q/results")
    queue.batches.append(
        [{"ReceiptHandle": "r1", "Body": succeeded_for(world, version, job_id).model_dump_json()}]
    )
    consumer.poll_once()
    assert queue.deleted == ["r1"]
    job = job_of(world, version["id"])
    assert (job.status, job.error) == ("failed", UNEXPECTED_RESULT)
    assert count(world, "artifacts", "project_version_id = :v", v=version["id"]) == 0


def test_a_failing_hook_rolls_the_result_back(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id

    def hook(repos: Any, v: Any) -> None:
        raise RuntimeError("validation could not be enqueued")

    with pytest.raises(RuntimeError):
        apply_result(world.db, succeeded_for(world, version, job_id), on_succeeded=hook)
    assert job_of(world, version["id"]).status == "queued"
    assert count(world, "artifacts", "project_version_id = :v", v=version["id"]) == 0


def test_the_consumer_deletes_applied_messages_and_leaves_the_rest(world: World) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    queue = FakeSqs()
    consumer = ResultConsumer(world.db, queue, "http://q/results")
    queue.batches.append(
        [
            {"ReceiptHandle": "ok", "Body": GenerationStarted(job_id=job_id).model_dump_json()},
            {"ReceiptHandle": "dup", "Body": GenerationStarted(job_id=job_id).model_dump_json()},
            {"ReceiptHandle": "junk", "Body": "not json"},
            {
                "ReceiptHandle": "extra",
                "Body": json.dumps({"type": "generation.started", "job_id": str(job_id), "x": 1}),
            },
            {
                "ReceiptHandle": "stranger",
                "Body": GenerationStarted(job_id=uuid.uuid4()).model_dump_json(),
            },
        ]
    )
    assert consumer.poll_once() == 5
    assert queue.deleted == ["ok", "dup"]  # the rest go to the dead-letter queue by redrive


def test_a_queue_error_is_logged_not_raised(world: World) -> None:
    class Broken(FakeSqs):
        def receive_message(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "ReceiveMessage")

    assert ResultConsumer(world.db, Broken(), "http://q").poll_once() == 0


# --- the system context stays out of routes ---


def test_no_router_uses_the_system_contexts() -> None:
    import pathlib

    for path in pathlib.Path(generation_module.__file__).parent.joinpath("routers").glob("*.py"):
        source = path.read_text()
        assert ".system(" not in source and "system_tenant" not in source, path.name


# --- metrics (task 9.1) ---


def capture_metrics(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float, dict[str, str]]]:
    seen: list[tuple[str, float, dict[str, str]]] = []

    def fake_emit(
        name: str, value: float = 1, *, unit: str = "Count", dimensions: Any = None
    ) -> None:
        seen.append((name, value, dict(dimensions or {})))

    monkeypatch.setattr("app.metrics.emit", fake_emit)
    return seen


def test_a_finished_job_counts_once_with_its_duration(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = capture_metrics(monkeypatch)
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    apply_result(world.db, GenerationStarted(job_id=job_id))
    assert seen == []  # starting is not finishing
    result = succeeded_for(world, version, job_id)
    apply_result(world.db, result)
    apply_result(world.db, result)  # a redelivery adds nothing
    assert [(n, d) for n, _, d in seen] == [
        ("GenerationJobs", {"Outcome": "succeeded"}),
        ("GenerationJobDuration", {"Outcome": "succeeded"}),
    ]
    assert seen[1][1] >= 0


def test_a_failed_job_counts_as_failed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = capture_metrics(monkeypatch)
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    apply_result(world.db, GenerationFailed(job_id=job_id, code="render_failed", message="No."))
    assert ("GenerationJobs", 1, {"Outcome": "failed"}) in seen


def test_a_rolled_back_result_counts_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = capture_metrics(monkeypatch)
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id

    def hook(repos: Any, v: Any) -> None:
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        apply_result(world.db, succeeded_for(world, version, job_id), on_succeeded=hook)
    assert seen == []
