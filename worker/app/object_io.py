"""Reading and writing the artifact bucket for a job, with failures mapped for `job_errors`.

A missing key is a permanent `files_missing` failure; throttling and connection errors are
`TransientError` (retried); anything else the bucket refuses is a permanent failure.
"""

from __future__ import annotations

from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from app.job_errors import JobFailure, classify

MAX_OBJECT_BYTES = 2_000_000


class ObjectStore(Protocol):
    def get_object(self, **kwargs: Any) -> Any: ...
    def put_object(self, **kwargs: Any) -> Any: ...


class ObjectIO:
    def __init__(self, store: ObjectStore, bucket: str) -> None:
        self._store = store
        self._bucket = bucket

    def get(self, key: str, *, limit: int = MAX_OBJECT_BYTES) -> bytes:
        try:
            response = self._store.get_object(Bucket=self._bucket, Key=key)
            body: bytes = response["Body"].read(limit + 1)
        except (ClientError, BotoCoreError) as exc:
            if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in (
                "NoSuchKey",
                "404",
            ):
                raise JobFailure(
                    "files_missing", "A stored project file could not be found."
                ) from exc
            raise classify(
                exc, rejected=JobFailure("storage_rejected", "Artifact storage refused the read.")
            ) from exc
        if len(body) > limit:
            raise JobFailure("files_modified", "A stored file is larger than allowed.")
        return body

    def put(self, key: str, body: bytes, content_type: str) -> None:
        try:
            self._store.put_object(
                Bucket=self._bucket, Key=key, Body=body, ContentType=content_type
            )
        except (ClientError, BotoCoreError) as exc:
            raise classify(
                exc,
                rejected=JobFailure("storage_rejected", "Artifact storage rejected the upload."),
            ) from exc
