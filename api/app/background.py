"""Background loops started with the API: the outbox publisher and the result consumer.

Both run in threads next to the web server and stop when it shuts down. They start only when
both queues are configured (`ApiSettings.background_enabled`), so unit tests and tools that
import the app run nothing in the background. A loop never crashes the process: an error is
logged (its class only) and the loop waits before trying again.
"""

import threading
from collections.abc import Callable
from typing import Any, cast

from lusiform_common import get_logger

from app.artifacts import get_artifact_store
from app.config import ApiSettings
from app.data.database import Database
from app.outbox import OutboxPublisher
from app.results import ResultConsumer

log = get_logger("api.background")

ERROR_BACKOFF_SECONDS = 5.0


def _resolve(sqs: Any, url: str | None, name: str | None) -> str:
    if url:
        return url
    return str(sqs.get_queue_url(QueueName=name)["QueueUrl"])


class BackgroundRunner:
    def __init__(self, settings: ApiSettings, db: Database) -> None:
        self._settings = settings
        self._db = db
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        import boto3

        sqs = boto3.client("sqs", region_name=self._settings.aws_region)
        self._spawn("outbox-publisher", lambda: self._publish_loop(sqs))
        self._spawn("result-consumer", lambda: self._consume_loop(sqs))

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=self._settings.result_poll_wait_seconds + 5)

    def _spawn(self, name: str, target: Callable[[], None]) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        self._threads.append(thread)

    def _publish_loop(self, sqs: Any) -> None:
        publisher: OutboxPublisher | None = None
        while not self._stop.is_set():
            try:
                if publisher is None:
                    url = _resolve(sqs, self._settings.job_queue_url, self._settings.job_queue_name)
                    from lusiform_common.messages import JOBS_QUEUE, VALIDATION_QUEUE

                    queues = {JOBS_QUEUE: url}
                    if self._settings.validation_queue_url or self._settings.validation_queue_name:
                        queues[VALIDATION_QUEUE] = _resolve(
                            sqs,
                            self._settings.validation_queue_url,
                            self._settings.validation_queue_name,
                        )
                    from lusiform_common.messages import APPLY_QUEUE, PLAN_QUEUE

                    st = self._settings
                    if st.plan_queue_url or st.plan_queue_name:
                        queues[PLAN_QUEUE] = _resolve(sqs, st.plan_queue_url, st.plan_queue_name)
                    if st.apply_queue_url or st.apply_queue_name:
                        queues[APPLY_QUEUE] = _resolve(sqs, st.apply_queue_url, st.apply_queue_name)
                    publisher = OutboxPublisher(self._db, sqs, queues)
                published = publisher.publish_once()
                if published:
                    log.info("outbox published", count=published)
                self._stop.wait(self._settings.outbox_poll_seconds)
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                log.error("outbox publisher error", error=type(exc).__name__)
                self._stop.wait(ERROR_BACKOFF_SECONDS)

    def _consume_loop(self, sqs: Any) -> None:
        consumer: ResultConsumer | None = None
        while not self._stop.is_set():
            try:
                if consumer is None:
                    url = _resolve(
                        sqs, self._settings.result_queue_url, self._settings.result_queue_name
                    )
                    consumer = ResultConsumer(
                        self._db,
                        cast(Any, sqs),
                        url,
                        store=get_artifact_store(),
                        wait_seconds=self._settings.result_poll_wait_seconds,
                    )
                consumer.poll_once()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                log.error("result consumer error", error=type(exc).__name__)
                self._stop.wait(ERROR_BACKOFF_SECONDS)
