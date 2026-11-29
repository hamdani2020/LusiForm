"""Failure handling shared by the job handlers (generation, validation, packaging).

A handler turns every failure into one of two things:

- `JobFailure`: it cannot succeed on a retry (bad input, a missing template, a tampered file).
  The handler reports a `failed` result and the message is deleted.
- `TransientError`: it may work next time (S3 throttling, a timeout). `retry_or_give_up` hides
  the message for a back-off and raises `RetryLater`; on the last allowed delivery it reports
  `failed` through the callback and leaves the message, and SQS moves it to the dead-letter
  queue. The queue's `maxReceiveCount` equals `max_attempts` (both 3).
"""

from __future__ import annotations

from collections.abc import Callable

from botocore.exceptions import BotoCoreError, ClientError

from app.config import WorkerSettings
from app.jobs import Job, LeaveOnQueue, RetryLater

MAX_BACKOFF_SECONDS = 900
TRANSIENT_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "SlowDown",
        "RequestTimeout",
        "RequestLimitExceeded",
        "ServiceUnavailable",
        "InternalError",
        "InternalFailure",
        "500",
        "503",
    }
)


class TransientError(Exception):
    """Something that may work on the next try (throttling, a timeout)."""


class JobFailure(Exception):  # noqa: N818 - domain name
    """The job cannot succeed. `code` is machine-readable; `message` is safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


def classify(exc: BaseException, *, rejected: JobFailure) -> Exception:
    """Map a boto error to `TransientError`, or to `rejected` (the caller's permanent failure)."""
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if error.get("Code") in TRANSIENT_CODES or int(status) >= 500:
            return TransientError()
        return rejected
    if isinstance(exc, BotoCoreError):  # connection errors, timeouts
        return TransientError()
    raise exc


def retry_or_give_up(
    job: Job,
    settings: WorkerSettings,
    *,
    give_up: Callable[[], None],
) -> None:
    """Raise `RetryLater` with a back-off, or on the last delivery call `give_up` and leave the
    message for the dead-letter queue. Always raises."""
    if job.receive_count >= settings.max_attempts:
        give_up()
        raise LeaveOnQueue("attempts exhausted; SQS moves the message to the dead-letter queue")
    delay = min(settings.retry_backoff_seconds * 2 ** (job.receive_count - 1), MAX_BACKOFF_SECONDS)
    raise RetryLater(delay)
