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


class ArtifactReader(Protocol):
    """Read-only access, which is all the result consumer needs."""

    def read(self, partner_id: uuid.UUID, key: str) -> bytes: ...


class ArtifactStore(ArtifactReader, Protocol):
    def write(self, partner_id: uuid.UUID, key: str, body: bytes, content_type: str) -> None: ...

    def size(self, partner_id: uuid.UUID, key: str) -> int | None: ...

    def presign(
        self, partner_id: uuid.UUID, key: str, *, filename: str, expires_in: int
    ) -> str: ...


class ArtifactUnavailable(Exception):  # noqa: N818 - domain name
    """The bucket could not be read (not configured, or S3 failed)."""


# A download link lives five minutes (validation-and-packaging requirement 5.4).
PRESIGN_SECONDS = 300


class S3ArtifactStore:
    def __init__(
        self,
        bucket: str | None,
        client: Any | None = None,
        signer: Any | None = None,
        public_endpoint_url: str | None = None,
    ) -> None:
        self._bucket = bucket
        self._client = client
        # The client that signs download links. It differs from `client` only locally, where
        # the browser reaches S3 at a different address than the API container does.
        self._signer = signer
        self._public_endpoint_url = public_endpoint_url

    def _owned(self, partner_id: uuid.UUID, key: str) -> None:
        if not key.startswith(f"{partner_id}/"):
            raise NotFound  # not this partner's object, whatever the caller thinks
        if not self._bucket:
            raise ArtifactUnavailable("ARTIFACT_BUCKET is not configured")

    def write(self, partner_id: uuid.UUID, key: str, body: bytes, content_type: str) -> None:
        """Store an object under the partner's own prefix."""
        self._owned(partner_id, key)
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._s3().put_object(Bucket=self._bucket, Key=key, Body=body, ContentType=content_type)
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactUnavailable(type(exc).__name__) from exc

    def size(self, partner_id: uuid.UUID, key: str) -> int | None:
        """The object's size in bytes, or None if it does not exist."""
        self._owned(partner_id, key)
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return int(self._s3().head_object(Bucket=self._bucket, Key=key)["ContentLength"])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise ArtifactUnavailable(type(exc).__name__) from exc
        except BotoCoreError as exc:
            raise ArtifactUnavailable(type(exc).__name__) from exc

    def presign(
        self, partner_id: uuid.UUID, key: str, *, filename: str, expires_in: int = PRESIGN_SECONDS
    ) -> str:
        """A link to download one of the partner's objects, valid for `expires_in` seconds.

        Signed locally with the task's credentials; no request is made. The file name is set by
        the caller from ids and numbers, never from user text.
        """
        self._owned(partner_id, key)
        if not 0 < expires_in <= PRESIGN_SECONDS:
            raise ValueError("a download link must expire within five minutes")
        from botocore.exceptions import BotoCoreError, ClientError

        signer = self._signer or self._signing_client()
        try:
            return str(
                signer.generate_presigned_url(
                    "get_object",
                    Params={
                        "Bucket": self._bucket,
                        "Key": key,
                        "ResponseContentDisposition": f'attachment; filename="{filename}"',
                    },
                    ExpiresIn=expires_in,
                )
            )
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactUnavailable(type(exc).__name__) from exc

    def _signing_client(self) -> Any:
        import boto3
        from botocore.config import Config

        self._signer = boto3.client(
            "s3",
            region_name=get_settings().aws_region,
            endpoint_url=self._public_endpoint_url,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )
        return self._signer

    def _s3(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("s3", region_name=get_settings().aws_region)
        return self._client

    def read(self, partner_id: uuid.UUID, key: str) -> bytes:
        self._owned(partner_id, key)
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            body = self._s3().get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactUnavailable(type(exc).__name__) from exc
        return cast(bytes, body)


@lru_cache
def get_artifact_store() -> ArtifactStore:
    settings = get_settings()
    return S3ArtifactStore(
        settings.artifact_bucket, public_endpoint_url=settings.artifact_public_endpoint_url
    )


def read_json(store: ArtifactReader, partner_id: uuid.UUID, key: str) -> dict[str, Any]:
    loaded = json.loads(store.read(partner_id, key))
    if not isinstance(loaded, dict):
        raise ArtifactUnavailable("artifact is not a JSON object")
    return loaded
