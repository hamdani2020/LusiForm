"""The AWS calls the sandbox workers make with their own task roles.

- `verify_role`: assume the partner's role with the external id, then ask STS who we are, and
  return the account id. The caller compares it with the account that was onboarded.
- `SecretsExternalIds`: read the partner's external id (inside the worker only).
- `S3StateSerial`: read the `serial` of a state object, and nothing else from it.

Nothing here logs a secret or a state value.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

MAX_STATE_BYTES = 50_000_000


class AccessDenied(Exception):  # noqa: N818 - domain name
    """The role could not be assumed. The message is safe to show; the cause is not kept."""


class StoreUnavailable(Exception):  # noqa: N818 - domain name
    """A read from Secrets Manager or the state bucket failed (may be retried)."""


class ExternalIds(Protocol):
    def read(self, partner_id: Any) -> str: ...


class RoleChecker(Protocol):
    def account_of(self, role_arn: str, external_id: str, session_name: str) -> str:
        """Assume the role and return the account STS reports. Raises `AccessDenied`."""
        ...


class StateSerial(Protocol):
    def serial(self, key: str) -> int: ...


class StsRoleChecker:
    def __init__(self, sts: Any, region: str) -> None:
        self._sts = sts
        self._region = region

    def account_of(self, role_arn: str, external_id: str, session_name: str) -> str:
        import boto3

        try:
            granted = self._sts.assume_role(
                RoleArn=role_arn,
                RoleSessionName=session_name,
                ExternalId=external_id,
                DurationSeconds=900,
            )["Credentials"]
            who = boto3.client(
                "sts",
                region_name=self._region,
                aws_access_key_id=granted["AccessKeyId"],
                aws_secret_access_key=granted["SecretAccessKey"],
                aws_session_token=granted["SessionToken"],
            ).get_caller_identity()
        except (ClientError, BotoCoreError):
            raise AccessDenied("The role could not be assumed.") from None
        return str(who["Account"])


class SecretsExternalIds:
    def __init__(self, client: Any) -> None:
        self._client = client

    def read(self, partner_id: Any) -> str:
        from lusiform_common.sandbox import external_id_name

        try:
            return str(
                self._client.get_secret_value(SecretId=external_id_name(partner_id))["SecretString"]
            )
        except (ClientError, BotoCoreError) as exc:
            raise StoreUnavailable("external id") from exc


class S3StateSerial:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def serial(self, key: str) -> int:
        try:
            body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read(
                MAX_STATE_BYTES + 1
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                return 0
            raise StoreUnavailable("state") from exc
        except BotoCoreError as exc:
            raise StoreUnavailable("state") from exc
        if len(body) > MAX_STATE_BYTES:
            raise StoreUnavailable("state")
        try:
            serial = json.loads(body)["serial"]
        except (ValueError, KeyError, TypeError) as exc:
            raise StoreUnavailable("state") from exc
        if not isinstance(serial, int) or isinstance(serial, bool) or serial < 0:
            raise StoreUnavailable("state")
        return serial
