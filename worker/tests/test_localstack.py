"""The worker against real SQS and S3 (LocalStack). Skipped when LocalStack is not running.

Run with the compose stack up (it needs LocalStack):
    docker compose run --rm worker uv run pytest tests/test_localstack.py

Each test creates its own queues and bucket, so runs never touch the dev queues. The queues
mirror `infra/modules/job-queue`: three receives, then the dead-letter queue.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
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
from app.main import Worker
from tests.templates_support import TEMPLATES_ROOT, full_parameters, load_fixture


@dataclass
class Stack:
    sqs: Any
    s3: Any
    jobs_url: str
    dlq_url: str
    results_url: str
    bucket: str


def _client(name: str) -> Any:
    config = Config(retries={"max_attempts": 1})
    return boto3.client(name, region_name="us-east-1", config=config)  # type: ignore[call-overload]


@pytest.fixture
def stack() -> Iterator[Stack]:
    sqs, s3 = _client("sqs"), _client("s3")
    try:
        sqs.list_queues()
    except (BotoCoreError, ClientError):
        pytest.skip("LocalStack is not reachable")
    tag = uuid.uuid4().hex[:10]
    dlq = sqs.create_queue(QueueName=f"it-jobs-dlq-{tag}")["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    jobs = sqs.create_queue(
        QueueName=f"it-jobs-{tag}",
        Attributes={
            "VisibilityTimeout": "2",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"}),
        },
    )["QueueUrl"]
    results = sqs.create_queue(QueueName=f"it-results-{tag}")["QueueUrl"]
    bucket = f"it-artifacts-{tag}"
    s3.create_bucket(Bucket=bucket)
    yield Stack(sqs, s3, jobs, dlq, results, bucket)
    for url in (jobs, dlq, results):
        sqs.delete_queue(QueueUrl=url)


def job_message(**overrides: Any) -> GenerateJob:
    data = load_fixture("az2")
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "partner_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "version_id": uuid.uuid4(),
        "version_number": 1,
        "template": "startup",
        "template_version": "1.0.0",
        "region": data["region"],
        "parameters": full_parameters(data),
        "display": {"project_name": "Checkout", "customer_name": "Acme"},
    }
    values.update(overrides)
    return GenerateJob(**values)


def worker_for(stack: Stack, store: Any = None, **overrides: Any) -> Worker:
    settings = WorkerSettings(
        job_queue_url=stack.jobs_url,
        result_queue_url=stack.results_url,
        artifact_bucket=stack.bucket,
        templates_dir=TEMPLATES_ROOT,
        poll_wait_seconds=1,
        retry_backoff_seconds=1,
        **overrides,
    )
    handler = GenerationHandler(settings, store or stack.s3, stack.sqs, stack.results_url)
    return Worker(settings, stack.sqs, {"generate": handler})


def drain(stack: Stack, url: str) -> list[str]:
    bodies: list[str] = []
    for _ in range(3):
        got = stack.sqs.receive_message(
            QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1, VisibilityTimeout=0
        )
        bodies = [m["Body"] for m in got.get("Messages", [])] or bodies
    return bodies


def results_of(stack: Stack) -> list[Any]:
    out = []
    for _ in range(3):
        got = stack.sqs.receive_message(
            QueueUrl=stack.results_url, MaxNumberOfMessages=10, WaitTimeSeconds=1
        )
        for m in got.get("Messages", []):
            out.append(parse_result(m["Body"]))
            stack.sqs.delete_message(QueueUrl=stack.results_url, ReceiptHandle=m["ReceiptHandle"])
    return out


def test_a_job_goes_through_real_queues_and_s3(stack: Stack) -> None:
    job = job_message()
    stack.sqs.send_message(QueueUrl=stack.jobs_url, MessageBody=job.model_dump_json())

    assert worker_for(stack).poll_once() == 1

    results = results_of(stack)
    kinds = [type(r) for r in results]
    assert kinds == [GenerationStarted, GenerationSucceeded]
    done = results[1]
    prefix = artifact_prefix(job.partner_id, job.project_id, 1)
    assert done.manifest.key == f"{prefix}manifest.json"
    listed = stack.s3.list_objects_v2(Bucket=stack.bucket, Prefix=prefix)["Contents"]
    assert len(listed) == done.file_count + 2  # project files, graph.json, manifest.json
    manifest = json.loads(
        stack.s3.get_object(Bucket=stack.bucket, Key=done.manifest.key)["Body"].read()
    )
    assert manifest["template_version"] == "1.0.0"
    # The job message was deleted: the queue is empty.
    assert drain(stack, stack.jobs_url) == []


def test_a_deterministic_failure_is_reported_once_and_the_message_is_deleted(stack: Stack) -> None:
    job = job_message(template_version="9.9.9")
    stack.sqs.send_message(QueueUrl=stack.jobs_url, MessageBody=job.model_dump_json())
    worker_for(stack).poll_once()

    results = results_of(stack)
    assert isinstance(results[-1], GenerationFailed)
    assert results[-1].code == "template_unavailable"
    assert drain(stack, stack.jobs_url) == []
    assert drain(stack, stack.dlq_url) == []


class AlwaysThrottled:
    def put_object(self, **_kwargs: Any) -> None:
        raise ClientError(
            {"Error": {"Code": "SlowDown"}, "ResponseMetadata": {"HTTPStatusCode": 503}},  # type: ignore[typeddict-item]
            "PutObject",
        )


def test_transient_errors_retry_three_times_then_fail_and_dead_letter(stack: Stack) -> None:
    job = job_message()
    stack.sqs.send_message(QueueUrl=stack.jobs_url, MessageBody=job.model_dump_json())
    worker = worker_for(stack, store=AlwaysThrottled())

    deadline = time.monotonic() + 60
    dead: list[str] = []
    while time.monotonic() < deadline and not dead:
        worker.poll_once()
        dead = drain(stack, stack.dlq_url)
    assert dead, "the job never reached the dead-letter queue"
    assert json.loads(dead[0])["job_id"] == str(job.job_id)

    results = results_of(stack)
    started = [r for r in results if isinstance(r, GenerationStarted)]
    failed = [r for r in results if isinstance(r, GenerationFailed)]
    assert len(started) == 3  # three attempts
    assert [f.code for f in failed] == ["storage_unavailable"]  # reported once
    assert drain(stack, stack.jobs_url) == []
