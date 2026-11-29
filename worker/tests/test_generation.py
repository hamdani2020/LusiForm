"""The generation job handler: success, failures, retries, and what leaves the worker."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from lusiform_common.messages import (
    GenerateJob,
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    artifact_prefix,
    parse_result,
)

from app.config import WorkerSettings
from app.generation import GenerationHandler
from app.graph import canonical_bytes, graph_sha256
from app.jobs import Job, LeaveOnQueue, RetryLater
from app.render import project_sha256, sha256_hex
from tests.templates_support import TEMPLATES_ROOT, VERSION_DIR, full_parameters, load_fixture

RESULTS_URL = "http://localstack:4566/queue/lusiform-results-local"
SECRET_NOTE = "SECRET-NOTE-do-not-leak"


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.types: dict[str, str] = {}
        self.failures: list[Exception] = []

    def put_object(self, **kwargs: Any) -> None:
        if self.failures:
            raise self.failures.pop(0)
        self.objects[kwargs["Key"]] = kwargs["Body"]
        self.types[kwargs["Key"]] = kwargs["ContentType"]


class FakeResults:
    def __init__(self) -> None:
        self.bodies: list[str] = []
        self.urls: list[str] = []

    def send_message(self, **kwargs: Any) -> None:
        self.urls.append(kwargs["QueueUrl"])
        self.bodies.append(kwargs["MessageBody"])

    def messages(self) -> list[Any]:
        return [parse_result(b) for b in self.bodies]


def settings(**overrides: Any) -> WorkerSettings:
    values: dict[str, Any] = {
        "job_queue_url": "http://x/jobs",
        "artifact_bucket": "artifacts",
        "templates_dir": TEMPLATES_ROOT,
        "retry_backoff_seconds": 10,
    }
    values.update(overrides)
    return WorkerSettings(**values)


def make_job(fixture: str = "az2", **overrides: Any) -> GenerateJob:
    data = load_fixture(fixture)
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "partner_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "version_id": uuid.uuid4(),
        "version_number": 2,
        "template": "startup",
        "template_version": "1.0.0",
        "region": data["region"],
        "parameters": full_parameters(data),
        "display": {"project_name": data["project_name"], "customer_name": data["customer_name"]},
    }
    values.update(overrides)
    return GenerateJob(**values)


def envelope(job: GenerateJob, receive_count: int = 1) -> Job:
    return Job(
        type="generate",
        job_id=job.job_id,
        payload=json.loads(job.model_dump_json()),
        receive_count=receive_count,
    )


def handler(
    store: FakeStore | None = None, results: FakeResults | None = None, **overrides: Any
) -> tuple[GenerationHandler, FakeStore, FakeResults]:
    store, results = store or FakeStore(), results or FakeResults()
    return GenerationHandler(settings(**overrides), store, results, RESULTS_URL), store, results


# --- success ---


def test_uploads_graph_project_and_manifest_under_the_partner_prefix() -> None:
    h, store, results = handler()
    job = make_job()
    h(envelope(job))

    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    assert prefix.startswith(f"{job.partner_id}/")
    assert all(key.startswith(prefix) for key in store.objects)
    assert f"{prefix}graph.json" in store.objects
    assert f"{prefix}manifest.json" in store.objects
    tf_keys = [k for k in store.objects if k.startswith(f"{prefix}terraform/")]
    assert f"{prefix}terraform/main.tf" in tf_keys
    assert f"{prefix}terraform/modules/network/main.tf" in tf_keys
    assert list(store.objects)[-1] == f"{prefix}manifest.json"  # written last
    assert all(url == RESULTS_URL for url in results.urls)


def test_publishes_started_then_succeeded_with_hashes_that_match_the_objects() -> None:
    h, store, results = handler()
    job = make_job()
    h(envelope(job))

    started, done = results.messages()
    assert isinstance(started, GenerationStarted) and started.job_id == job.job_id
    assert isinstance(done, GenerationSucceeded) and done.job_id == job.job_id
    assert sha256_hex(store.objects[done.manifest.key]) == done.manifest.sha256
    assert sha256_hex(store.objects[done.graph.key]) == done.graph.sha256
    files = {
        k.removeprefix(done.terraform.key): v
        for k, v in store.objects.items()
        if k.startswith(done.terraform.key)
    }
    assert len(files) == done.file_count
    assert project_sha256(files) == done.terraform.sha256
    manifest = json.loads(store.objects[done.manifest.key])
    assert manifest["graph_sha256"] == done.graph.sha256
    assert set(manifest["files"]) == set(files)


def test_the_output_is_the_same_bytes_as_the_template_golden_project() -> None:
    h, store, _ = handler()
    data = load_fixture("az2")
    job = make_job("az2")
    h(envelope(job))
    prefix = f"{artifact_prefix(job.partner_id, job.project_id, job.version_number)}terraform/"
    golden = json.loads((VERSION_DIR / "fixtures" / "golden" / "az2" / "manifest.json").read_text())
    # main.tf and friends depend on the project's name prefix, which is derived from its id
    # here and fixed in the fixture, so compare the files that do not.
    for path, digest in golden["files"].items():
        if path.startswith("modules/"):
            assert sha256_hex(store.objects[prefix + path]) == digest, path
    assert data["region"] == job.region


def test_a_repeat_run_writes_identical_bytes() -> None:
    job = make_job()
    first, second = FakeStore(), FakeStore()
    handler(first)[0](envelope(job))
    handler(second)[0](envelope(job))
    assert first.objects == second.objects


def test_content_types() -> None:
    h, store, _ = handler()
    h(envelope(make_job()))
    assert {t for k, t in store.types.items() if k.endswith(".json")} == {"application/json"}
    assert {t for k, t in store.types.items() if k.endswith(".tf")} == {"text/plain; charset=utf-8"}


# --- what leaves the worker ---


def test_neither_objects_nor_results_contain_notes_or_credentials() -> None:
    h, store, results = handler()
    job = make_job()
    body = json.loads(job.model_dump_json())
    body["notes"] = SECRET_NOTE  # the contract forbids it, so the job is rejected unread
    h(Job(type="generate", job_id=job.job_id, payload=body))
    assert store.objects == {}
    failed = results.messages()[-1]
    assert isinstance(failed, GenerationFailed) and failed.code == "invalid_job"
    assert SECRET_NOTE not in "".join(results.bodies)

    h2, store2, results2 = handler()
    h2(envelope(job))
    everything = b"".join(store2.objects.values()).decode() + "".join(results2.bodies)
    assert SECRET_NOTE not in everything
    assert not re.search(r"(?<![\w.-])\d{12}(?![\w.-])", everything), "an account id"


def test_logs_carry_ids_but_never_parameters_or_names(capsys: pytest.CaptureFixture[str]) -> None:
    from lusiform_common import configure_logging

    configure_logging("lusiform-worker", "INFO")
    h, _, _ = handler()
    job = make_job()
    h(envelope(job))
    out = capsys.readouterr().out
    assert str(job.job_id) in out
    assert job.display.project_name not in out
    assert job.display.customer_name not in out
    assert "task_size" not in out


# --- deterministic failures: reported, not retried ---


def failed_code(results: FakeResults) -> str:
    last = results.messages()[-1]
    assert isinstance(last, GenerationFailed)
    return last.code


def test_invalid_parameters_fail_at_once_without_echoing_values() -> None:
    bad = full_parameters(load_fixture("az2"))
    bad["compute"]["min_tasks"] = 999
    h, store, results = handler()
    h(envelope(make_job(parameters=bad)))
    assert store.objects == {}
    assert failed_code(results) == "invalid_parameters"
    assert "999" not in "".join(results.bodies)


def test_an_unbundled_template_version_fails_at_once() -> None:
    h, store, results = handler()
    h(envelope(make_job(template_version="9.9.9")))
    assert store.objects == {}
    assert failed_code(results) == "template_unavailable"


def test_a_path_cannot_be_smuggled_through_the_template_name(tmp_path: Path) -> None:
    (tmp_path / "secret").mkdir()
    h, store, results = handler()
    with pytest.raises(ValueError):  # the contract refuses it before the handler runs
        make_job(template="../secret")
    assert store.objects == {} and results.bodies == []


def test_a_malformed_body_is_reported_and_not_retried() -> None:
    h, store, results = handler()
    job = Job(type="generate", job_id=uuid.uuid4(), payload={"type": "generate"})
    h(job)
    assert failed_code(results) == "invalid_job"
    assert store.objects == {}


def test_a_storage_rejection_is_a_failure_not_a_retry() -> None:
    denied = ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
    h, _, results = handler(FakeStore())
    h._store.failures.append(denied)  # type: ignore[attr-defined]
    h(envelope(make_job()))
    assert failed_code(results) == "storage_rejected"


def test_an_unexpected_error_becomes_a_safe_failed_result(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.generation as generation

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("SECRET-NOTE internal detail")

    monkeypatch.setattr(generation, "build_graph", boom)
    h, _, results = handler()
    h(envelope(make_job()))
    assert failed_code(results) == "internal_error"
    assert "internal detail" not in "".join(results.bodies)


# --- transient failures: retry, then give up ---


def throttle() -> ClientError:
    response: Any = {"Error": {"Code": "SlowDown"}, "ResponseMetadata": {"HTTPStatusCode": 503}}
    return ClientError(response, "PutObject")


def test_a_transient_error_is_retried_with_a_growing_backoff() -> None:
    for attempt, delay in ((1, 10), (2, 20)):
        store = FakeStore()
        store.failures.append(throttle())
        h, _, results = handler(store)
        with pytest.raises(RetryLater) as raised:
            h(envelope(make_job(), receive_count=attempt))
        assert raised.value.delay_seconds == delay
        # Only "started" was reported: the job is not failed yet.
        assert [type(m) for m in results.messages()] == [GenerationStarted]


def test_connection_errors_are_transient_too() -> None:
    store = FakeStore()
    store.failures.append(EndpointConnectionError(endpoint_url="http://s3"))
    h, _, _ = handler(store)
    with pytest.raises(RetryLater):
        h(envelope(make_job(), receive_count=1))


def test_after_the_last_attempt_it_reports_failed_and_leaves_the_message_for_the_dlq() -> None:
    store = FakeStore()
    store.failures.append(throttle())
    h, _, results = handler(store)
    with pytest.raises(LeaveOnQueue) as raised:
        h(envelope(make_job(), receive_count=3))
    assert not isinstance(raised.value, RetryLater)
    assert failed_code(results) == "storage_unavailable"


def test_a_retry_that_succeeds_reports_success() -> None:
    store = FakeStore()
    store.failures.append(throttle())
    job = make_job()
    h, _, results = handler(store)
    with pytest.raises(RetryLater):
        h(envelope(job, receive_count=1))
    h(envelope(job, receive_count=2))
    assert isinstance(results.messages()[-1], GenerationSucceeded)


def test_backoff_is_capped() -> None:
    store = FakeStore()
    store.failures.append(throttle())
    h, _, _ = handler(store, retry_backoff_seconds=600, max_attempts=10)
    with pytest.raises(RetryLater) as raised:
        h(envelope(make_job(), receive_count=5))
    assert raised.value.delay_seconds == 900


# --- construction ---


def test_the_handler_needs_a_bucket() -> None:
    with pytest.raises(ValueError, match="ARTIFACT_BUCKET"):
        GenerationHandler(settings(artifact_bucket=None), FakeStore(), FakeResults(), RESULTS_URL)


def test_graph_hash_in_the_manifest_is_the_canonical_graph_hash() -> None:
    h, store, results = handler()
    h(envelope(make_job()))
    done = results.messages()[-1]
    assert graph_sha256(json.loads(store.objects[done.graph.key])) == done.graph.sha256
    assert (
        canonical_bytes(json.loads(store.objects[done.graph.key])) == store.objects[done.graph.key]
    )
