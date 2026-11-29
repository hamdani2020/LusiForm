"""Reading artifacts (graphs) from the artifact bucket, for the caller's partner only.

Every artifact key starts with the partner id (`<partner>/<project>/v<n>/...`). `read` refuses a
key that does not start with the caller's own partner id, so even a wrong key from the database
could not open another partner's object (generation-pipeline requirement 8.2).
"""

import json
import uuid
from functools import lru_cache
from typing import Any, Protocol, cast

from app.config import get_settings
from app.errors import NotFound


class ArtifactStore(Protocol):
    def read(self, partner_id: uuid.UUID, key: str) -> bytes: ...


class ArtifactUnavailable(Exception):  # noqa: N818 - domain name
    """The bucket could not be read (not configured, or S3 failed)."""


class S3ArtifactStore:
    def __init__(self, bucket: str | None, client: Any | None = None) -> None:
        self._bucket = bucket
        self._client = client

    def read(self, partner_id: uuid.UUID, key: str) -> bytes:
        if not key.startswith(f"{partner_id}/"):
            raise NotFound  # not this partner's object, whatever the caller thinks
        if not self._bucket:
            raise ArtifactUnavailable("ARTIFACT_BUCKET is not configured")
        from botocore.exceptions import BotoCoreError, ClientError

        if self._client is None:
            import boto3

            self._client = boto3.client("s3", region_name=get_settings().aws_region)
        try:
            body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactUnavailable(type(exc).__name__) from exc
        return cast(bytes, body)


@lru_cache
def get_artifact_store() -> ArtifactStore:
    return S3ArtifactStore(get_settings().artifact_bucket)


def read_json(store: ArtifactStore, partner_id: uuid.UUID, key: str) -> dict[str, Any]:
    loaded = json.loads(store.read(partner_id, key))
    if not isinstance(loaded, dict):
        raise ArtifactUnavailable("artifact is not a JSON object")
    return loaded
