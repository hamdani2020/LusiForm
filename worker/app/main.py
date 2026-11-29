"""Worker entrypoint: long-poll the SQS job queue and dispatch jobs.

No job handlers exist yet (foundation spec). Unknown job types are logged and left on the
queue for the specs that add them. Shutdown: SIGTERM/SIGINT set a stop flag; the loop
finishes the current poll (at most `poll_wait_seconds`, 20 s by default, inside ECS's 30 s
stop timeout) and exits.
"""

import dataclasses
import signal
import threading
from collections.abc import Mapping
from types import FrameType
from typing import Any, Protocol, cast

from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common import bind_log_context, clear_log_context, configure_logging, get_logger

from app.config import WorkerSettings
from app.jobs import (
    HANDLERS,
    Handler,
    LeaveOnQueue,
    MalformedJob,
    Outcome,
    RetryLater,
    dispatch,
    parse,
)

log = get_logger("worker")


class QueueClient(Protocol):
    """The subset of the boto3 SQS client the worker uses (so tests can stub it)."""

    def receive_message(self, **kwargs: Any) -> Mapping[str, Any]: ...
    def delete_message(self, **kwargs: Any) -> Any: ...
    def change_message_visibility(self, **kwargs: Any) -> Any: ...
    def get_queue_url(self, **kwargs: Any) -> Mapping[str, Any]: ...


def sqs_client(settings: WorkerSettings) -> QueueClient:
    import boto3

    # Endpoint (LocalStack locally) and credentials come from the standard AWS
    # environment (AWS_ENDPOINT_URL, task role), not from Lusiform settings.
    return cast(QueueClient, boto3.client("sqs", region_name=settings.aws_region))


def resolve_queue_url(settings: WorkerSettings, client: QueueClient) -> str:
    if settings.job_queue_url:
        return settings.job_queue_url
    response = client.get_queue_url(QueueName=settings.job_queue_name)
    return str(response["QueueUrl"])


def resolve_result_queue_url(settings: WorkerSettings, client: QueueClient) -> str:
    if settings.result_queue_url:
        return settings.result_queue_url
    if not settings.result_queue_name:
        raise RuntimeError("set RESULT_QUEUE_URL or RESULT_QUEUE_NAME")
    response = client.get_queue_url(QueueName=settings.result_queue_name)
    return str(response["QueueUrl"])


def build_handlers(settings: WorkerSettings, client: QueueClient) -> dict[str, Handler]:
    """The job handlers for this process's role.

    `generation` renders, draws diagrams and packages. `validator` only validates: it runs in a task
    with no internet and a separate queue, so it never receives another worker's jobs.
    """
    import boto3

    store = cast(Any, boto3.client("s3", region_name=settings.aws_region))
    results_url = resolve_result_queue_url(settings, client)
    handlers = dict(HANDLERS)
    if settings.worker_role == "validator":
        from app.validation.handler import JOB_TYPE as VALIDATE
        from app.validation.handler import ValidationHandler

        handlers[VALIDATE] = ValidationHandler(settings, store, cast(Any, client), results_url)
        return handlers

    if settings.worker_role in ("plan", "apply"):
        return _sandbox_handlers(settings, store, cast(Any, client), results_url, handlers)

    from app.diagram.handler import JOB_TYPE as DIAGRAM
    from app.diagram.handler import DiagramHandler
    from app.generation import JOB_TYPE, GenerationHandler
    from app.packaging import JOB_TYPE as PACKAGE
    from app.packaging import PackageHandler

    handlers[JOB_TYPE] = GenerationHandler(settings, store, cast(Any, client), results_url)
    handlers[PACKAGE] = PackageHandler(settings, store, cast(Any, client), results_url)
    handlers[DIAGRAM] = DiagramHandler(settings, store, cast(Any, client), results_url)
    return handlers


def _sandbox_handlers(
    settings: WorkerSettings,
    store: Any,
    client: Any,
    results_url: str,
    handlers: dict[str, Handler],
) -> dict[str, Handler]:
    """Plan worker: verify and plan. Apply worker: verify and apply. Never the other's job."""
    import boto3

    from app.sandbox import handlers as sandbox
    from app.sandbox.access import S3StateSerial, SecretsExternalIds, StsRoleChecker
    from app.sandbox.terraform import SubprocessTerraform

    region = settings.aws_region
    if not settings.state_bucket:
        raise RuntimeError("set STATE_BUCKET")
    parts: dict[str, Any] = {
        "externals": SecretsExternalIds(boto3.client("secretsmanager", region_name=region)),
        "roles": StsRoleChecker(boto3.client("sts", region_name=region), region),
        "state": S3StateSerial(boto3.client("s3", region_name=region), settings.state_bucket),
        "terraform": lambda access: SubprocessTerraform(
            access, timeout_seconds=settings.terraform_timeout_seconds
        ),
    }
    handlers[sandbox.VERIFY] = sandbox.VerifyHandler(settings, store, client, results_url, **parts)
    if settings.worker_role == "plan":
        handlers[sandbox.PLAN] = sandbox.PlanHandler(settings, store, client, results_url, **parts)
    else:
        handlers[sandbox.APPLY] = sandbox.ApplyHandler(
            settings, store, client, results_url, **parts
        )
    return handlers


class Worker:
    def __init__(
        self,
        settings: WorkerSettings,
        client: QueueClient,
        handlers: Mapping[str, Handler] = HANDLERS,
    ) -> None:
        self._settings = settings
        self._client = client
        self._handlers = handlers
        self._queue_url: str | None = None

    def run(self, stop: threading.Event) -> None:
        log.info("worker started", environment=self._settings.environment)
        while not stop.is_set():
            try:
                self.poll_once()
            except (BotoCoreError, ClientError) as exc:
                # Queue unreachable or refused: back off, keep running, never crash-loop.
                log.error("job queue error", error=type(exc).__name__)
                stop.wait(self._settings.error_backoff_seconds)
        log.info("worker stopped")

    def poll_once(self) -> int:
        """One long poll. Returns the number of messages received."""
        if self._queue_url is None:
            self._queue_url = resolve_queue_url(self._settings, self._client)
        response = self._client.receive_message(
            QueueUrl=self._queue_url,
            MaxNumberOfMessages=self._settings.max_messages,
            WaitTimeSeconds=self._settings.poll_wait_seconds,
            AttributeNames=["ApproximateReceiveCount"],
        )
        messages = response.get("Messages", [])
        for message in messages:
            self._handle(message)
        return len(messages)

    def _handle(self, message: Mapping[str, Any]) -> None:
        message_id = str(message.get("MessageId", ""))
        bind_log_context(request_id=message_id or None)
        try:
            try:
                job = parse(str(message.get("Body", "")))
            except MalformedJob as exc:
                log.warning(
                    "malformed job message left on queue", message_id=message_id, reason=str(exc)
                )
                return
            count = int(message.get("Attributes", {}).get("ApproximateReceiveCount", 1))
            job = dataclasses.replace(job, receive_count=count)
            try:
                outcome = dispatch(job, self._handlers)
            except RetryLater as retry:
                # A transient failure: hide the message for a back-off, then it is delivered again.
                self._client.change_message_visibility(
                    QueueUrl=self._queue_url,
                    ReceiptHandle=message["ReceiptHandle"],
                    VisibilityTimeout=retry.delay_seconds,
                )
                log.warning(
                    "job will be retried",
                    job_type=job.type,
                    job_id=str(job.job_id),
                    attempt=count,
                    delay_seconds=retry.delay_seconds,
                )
                return
            except LeaveOnQueue:
                log.warning(
                    "job left on queue",
                    job_type=job.type,
                    job_id=str(job.job_id),
                    attempt=count,
                )
                return
            except Exception as exc:  # noqa: BLE001 - one bad job must not stop the worker
                # Only the exception type is logged: its text could carry job data.
                log.error(
                    "job handler crashed; left on queue",
                    job_type=job.type,
                    job_id=str(job.job_id),
                    error=type(exc).__name__,
                )
                return
            if outcome is Outcome.UNKNOWN_TYPE:
                log.warning(
                    "no handler for job type; left on queue",
                    job_type=job.type,
                    job_id=str(job.job_id),
                    message_id=message_id,
                )
                return
            self._client.delete_message(
                QueueUrl=self._queue_url, ReceiptHandle=message["ReceiptHandle"]
            )
            log.info("job done", job_type=job.type, job_id=str(job.job_id))
        finally:
            clear_log_context()


def install_signal_handlers(stop: threading.Event) -> None:
    def _handle(signum: int, _frame: FrameType | None) -> None:
        log.info("shutdown requested", signal=signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def main() -> None:
    settings = WorkerSettings()
    configure_logging(settings.service_name, settings.log_level)
    stop = threading.Event()
    install_signal_handlers(stop)
    client = sqs_client(settings)
    Worker(settings, client, build_handlers(settings, client)).run(stop)


if __name__ == "__main__":
    main()
