"""The AWS calls the API makes for sandbox deployment: the external id and the state serial.

Both are small protocols so tests can replace them; the real classes use boto3 with the API task
role. Neither value is ever logged, returned by an ordinary endpoint, or stored in the database:
the database holds only the secret's ARN.
"""

from __future__ import annotations

import json
import secrets
import uuid
from functools import lru_cache
from typing import Any, Protocol

from lusiform_common.sandbox import external_id_name, state_key

from app.config import get_settings


class SandboxAwsError(Exception):
    """An AWS call failed. The message is generic; the cause is never shown."""


class ExternalIdStore(Protocol):
    def create(self, partner_id: uuid.UUID) -> str:
        """Make and store a new external id. Returns the secret's ARN (the reference)."""
        ...

    def read(self, ref: str) -> str: ...


class StateReader(Protocol):
    def serial(self, partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int) -> int:
        """The Terraform state serial of the version's sandbox state, or 0 if there is none."""
        ...


class SecretsManagerExternalIds:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _sm(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("secretsmanager", region_name=get_settings().aws_region)
        return self._client

    def create(self, partner_id: uuid.UUID) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        name = external_id_name(partner_id)
        try:
            try:
                made = self._sm().create_secret(
                    Name=name,
                    SecretString=secrets.token_urlsafe(32),
                    Description="Lusiform sandbox external id. Do not share.",
                )
                return str(made["ARN"])
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ResourceExistsException":
                    raise
                # The secret outlived an account row: keep the id the partner may already use.
                return str(self._sm().describe_secret(SecretId=name)["ARN"])
        except (BotoCoreError, ClientError) as exc:
            raise SandboxAwsError("the external id could not be stored") from exc

    def read(self, ref: str) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return str(self._sm().get_secret_value(SecretId=ref)["SecretString"])
        except (BotoCoreError, ClientError) as exc:
            raise SandboxAwsError("the external id could not be read") from exc


class S3StateReader:
    """Reads the `serial` field of a Terraform state object and nothing else.

    The state body can hold resource attributes, so it is parsed in memory, only the serial is
    kept, and nothing from it is logged or returned.
    """

    MAX_BYTES = 50_000_000

    def __init__(self, bucket: str | None, client: Any | None = None) -> None:
        self._bucket = bucket
        self._client = client

    def serial(self, partner_id: uuid.UUID, project_id: uuid.UUID, version_number: int) -> int:
        from botocore.exceptions import BotoCoreError, ClientError

        if not self._bucket:
            raise SandboxAwsError("the state bucket is not configured")
        if self._client is None:
            import boto3

            self._client = boto3.client("s3", region_name=get_settings().aws_region)
        try:
            body = self._client.get_object(
                Bucket=self._bucket, Key=state_key(partner_id, project_id, version_number)
            )["Body"].read(self.MAX_BYTES + 1)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                return 0
            raise SandboxAwsError("the sandbox state could not be read") from exc
        except BotoCoreError as exc:
            raise SandboxAwsError("the sandbox state could not be read") from exc
        if len(body) > self.MAX_BYTES:
            raise SandboxAwsError("the sandbox state is too large to check")
        try:
            serial = json.loads(body)["serial"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SandboxAwsError("the sandbox state is not valid") from exc
        if not isinstance(serial, int) or isinstance(serial, bool) or serial < 0:
            raise SandboxAwsError("the sandbox state is not valid")
        return serial


@lru_cache
def get_external_ids() -> ExternalIdStore:
    return SecretsManagerExternalIds()


@lru_cache
def get_state_reader() -> StateReader:
    return S3StateReader(get_settings().state_bucket)
