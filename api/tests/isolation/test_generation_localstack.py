"""The outbox publisher and result consumer against real SQS (LocalStack).

Skipped when LocalStack is not running. Each test creates its own queues. The worker's half
of the round trip is tested in `worker/tests/test_localstack.py` against the same contracts.
"""

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common.messages import GenerateJob, GenerationStarted, GenerationSucceeded

from app.outbox import OutboxPublisher
from app.results import ResultConsumer
from tests.isolation.test_generation_jobs import job_of, one_version, succeeded_for
from tests.isolation.test_versions_api import templates  # noqa: F401
from tests.isolation.world import World


@dataclass
class Queues:
    sqs: Any
    jobs: str
    results: str


@pytest.fixture
def queues() -> Iterator[Queues]:
    sqs = boto3.client("sqs", region_name="us-east-1", config=Config(retries={"max_attempts": 1}))
    try:
        sqs.list_queues()
    except (BotoCoreError, ClientError):
        pytest.skip("LocalStack is not reachable")
    tag = uuid.uuid4().hex[:10]
    jobs = sqs.create_queue(QueueName=f"it-api-jobs-{tag}")["QueueUrl"]
    results = sqs.create_queue(
        QueueName=f"it-api-results-{tag}", Attributes={"VisibilityTimeout": "1"}
    )["QueueUrl"]
    yield Queues(sqs, jobs, results)
    sqs.delete_queue(QueueUrl=jobs)
    sqs.delete_queue(QueueUrl=results)


def test_a_new_version_reaches_the_real_jobs_queue_exactly_once(
    world: World, queues: Queues
) -> None:
    _, version = one_version(world)
    publisher = OutboxPublisher(world.db, queues.sqs, {"jobs": queues.jobs})
    assert publisher.publish_once() == 1
    assert publisher.publish_once() == 0

    got = queues.sqs.receive_message(
        QueueUrl=queues.jobs, MaxNumberOfMessages=10, WaitTimeSeconds=1
    )
    messages = got.get("Messages", [])
    assert len(messages) == 1
    job = GenerateJob.model_validate_json(messages[0]["Body"])
    assert job.version_id == uuid.UUID(version["id"])
    assert job.job_id == job_of(world, version["id"]).id


def test_results_on_the_real_queue_are_applied_and_deleted(world: World, queues: Queues) -> None:
    _, version = one_version(world)
    job_id = job_of(world, version["id"]).id
    for message in (GenerationStarted(job_id=job_id), succeeded_for(world, version, job_id)):
        queues.sqs.send_message(QueueUrl=queues.results, MessageBody=message.model_dump_json())
    queues.sqs.send_message(QueueUrl=queues.results, MessageBody="garbage")

    consumer = ResultConsumer(world.db, queues.sqs, queues.results, wait_seconds=1)
    received = sum(consumer.poll_once() for _ in range(3))
    assert received >= 3

    assert job_of(world, version["id"]).status == "succeeded"
    assert isinstance(succeeded_for(world, version, job_id), GenerationSucceeded)
    # Applied messages are gone; the garbage one is still there for the dead-letter queue.
    time.sleep(1.5)  # let its short visibility timeout lapse
    remaining = queues.sqs.receive_message(
        QueueUrl=queues.results, MaxNumberOfMessages=10, WaitTimeSeconds=1, VisibilityTimeout=0
    ).get("Messages", [])
    assert [m["Body"] for m in remaining] == ["garbage"]
