"""The outbox publisher: sends queued messages to SQS after the transaction that wrote them.

A job is written to the `outbox` table in the same transaction as the version it belongs to, so
a crash between commit and publish never loses it. The publisher sends unpublished rows and
marks each published only after SQS accepted it. If the process dies after the send and before
the mark, the message is sent again: delivery is at least once, and the worker handles a repeat
(a re-run writes identical bytes and the API ignores a result for a finished job).

A failed send leaves the row unpublished, counts the attempt and keeps the error class (never
the payload), so the next pass tries again. Only identifiers and counts are logged.
"""

import json
from collections.abc import Mapping
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from lusiform_common import get_logger

from app.data.database import Database

log = get_logger("api.outbox")


class QueueSender(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


class OutboxPublisher:
    def __init__(
        self,
        db: Database,
        sqs: QueueSender,
        queue_urls: Mapping[str, str],
        *,
        batch_size: int = 10,
    ) -> None:
        self._db = db
        self._sqs = sqs
        self._queue_urls = queue_urls
        self._batch = batch_size

    def publish_once(self) -> int:
        """Send up to one batch of waiting messages. Returns how many were published."""
        published = 0
        with self._db.system() as system:
            for message in system.outbox.claim(self._batch):
                url = self._queue_urls.get(message.queue)
                if url is None:
                    system.outbox.mark_failed(message.id, "unknown_queue")
                    log.error("outbox message names an unknown queue", message_id=str(message.id))
                    continue
                try:
                    self._sqs.send_message(
                        QueueUrl=url,
                        MessageBody=json.dumps(message.payload, separators=(",", ":")),
                    )
                except (BotoCoreError, ClientError) as exc:
                    system.outbox.mark_failed(message.id, type(exc).__name__)
                    log.warning(
                        "outbox publish failed; will retry",
                        message_id=str(message.id),
                        error=type(exc).__name__,
                    )
                    continue
                system.outbox.mark_published(message.id)
                published += 1
        return published
