"""Running Terraform, and the AWS access it needs.

`TerraformRunner` is a protocol so the handlers are tested with a fake; `SubprocessTerraform` is
the real one. It never passes `-auto-approve` (an apply always names a saved plan file), never
sets `TF_LOG`, and returns text for the caller to scrub: nothing here logs Terraform output.

The partner's credentials never enter this process's environment. Terraform reaches the partner
account through an AWS config file with a role profile (`role_arn`, `external_id`,
`credential_source = EcsContainer`), so the AWS SDK inside the provider assumes the role itself and
renews the session. The state bucket is reached through a second profile with no role, which is the
worker's own task role. The config file is written with mode 0600 in a scratch folder and deleted
with it.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

PARTNER_PROFILE = "partner"
STATE_PROFILE = "state"


class TerraformError(Exception):
    """A Terraform command failed. `output` may hold values: scrub it before it goes anywhere."""

    def __init__(self, command: str, output: str, *, timed_out: bool = False) -> None:
        super().__init__(f"terraform {command} failed")
        self.command = command
        self.output = output
        self.timed_out = timed_out


class TerraformRunner(Protocol):
    def version(self) -> str: ...
    def init(self, workdir: Path, *, backend: Mapping[str, str]) -> None: ...
    def plan(self, workdir: Path, *, destroy: bool, var_file: Path, out: str) -> None: ...
    def show_json(self, workdir: Path, plan_file: str) -> dict[str, Any]: ...
    def show_text(self, workdir: Path, plan_file: str) -> str: ...
    def apply(self, workdir: Path, plan_file: str) -> str: ...
    def outputs(self, workdir: Path) -> dict[str, Any]: ...


@dataclass(frozen=True)
class AccessConfig:
    """Where the AWS config file is and which profile is the partner's."""

    config_file: Path


def write_access_config(
    folder: Path,
    *,
    role_arn: str,
    external_id: str,
    session_name: str,
    region: str,
    credential_source: str = "EcsContainer",
) -> AccessConfig:
    """Write the two-profile AWS config used by Terraform. Mode 0600; the folder is temporary."""
    path = folder / "aws-config"
    body = (
        f"[profile {PARTNER_PROFILE}]\n"
        f"role_arn = {role_arn}\n"
        f"external_id = {external_id}\n"
        f"role_session_name = {session_name}\n"
        f"credential_source = {credential_source}\n"
        f"region = {region}\n\n"
        f"[profile {STATE_PROFILE}]\n"
        f"region = {region}\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(body)
    return AccessConfig(path)


def backend_config(bucket: str, key: str, region: str) -> dict[str, str]:
    """`-backend-config` values. Locking and encryption are fixed in the generated `main.tf`
    (`use_lockfile = true`, `encrypt = true`); the state is read with the worker's own role."""
    return {"bucket": bucket, "key": key, "region": region, "profile": STATE_PROFILE}


class SubprocessTerraform:
    # Environment passed through. Everything else (including any AWS_* credential variable) is
    # dropped, so only the container credentials the task role needs reach Terraform.
    PASS = (
        "PATH",
        "HOME",
        "TF_CLI_CONFIG_FILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
        "AWS_ENDPOINT_URL",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "TERRAFORM_BINARY",
    )

    def __init__(
        self, access: AccessConfig, *, timeout_seconds: float = 3000.0, binary: str = "terraform"
    ) -> None:
        self._access = access
        self._timeout = timeout_seconds
        self._binary = binary

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in self.PASS}
        env.update(
            {
                "AWS_CONFIG_FILE": str(self._access.config_file),
                "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
                "AWS_PROFILE": PARTNER_PROFILE,
                "TF_IN_AUTOMATION": "1",
                "TF_INPUT": "0",
                "CHECKPOINT_DISABLE": "1",
            }
        )
        return env

    def _run(self, workdir: Path, *args: str) -> str:
        try:
            done = subprocess.run(  # noqa: S603 - fixed binary, fixed arguments
                [self._binary, *args],
                cwd=workdir,
                env=self._env(),
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TerraformError(args[0], "", timed_out=True) from exc
        output = (done.stdout or "") + (done.stderr or "")
        if done.returncode != 0:
            raise TerraformError(args[0], output)
        return done.stdout or ""

    def version(self) -> str:
        data = json.loads(self._run(Path.cwd(), "version", "-json"))
        return str(data["terraform_version"])

    def init(self, workdir: Path, *, backend: Mapping[str, str]) -> None:
        flags = [f"-backend-config={k}={v}" for k, v in sorted(backend.items())]
        self._run(workdir, "init", "-input=false", "-no-color", "-reconfigure", *flags)

    def plan(self, workdir: Path, *, destroy: bool, var_file: Path, out: str) -> None:
        args = [
            "plan",
            "-input=false",
            "-no-color",
            "-lock-timeout=60s",
            f"-var-file={var_file}",
            f"-out={out}",
        ]
        if destroy:
            args.append("-destroy")
        self._run(workdir, *args)

    def show_json(self, workdir: Path, plan_file: str) -> dict[str, Any]:
        loaded = json.loads(self._run(workdir, "show", "-json", plan_file))
        if not isinstance(loaded, dict):
            raise TerraformError("show", "")
        return loaded

    def show_text(self, workdir: Path, plan_file: str) -> str:
        return self._run(workdir, "show", "-no-color", plan_file)

    def apply(self, workdir: Path, plan_file: str) -> str:
        # A saved plan: Terraform applies exactly it, with no new plan and no prompt.
        return self._run(
            workdir, "apply", "-input=false", "-no-color", "-lock-timeout=60s", plan_file
        )

    def outputs(self, workdir: Path) -> dict[str, Any]:
        loaded = json.loads(self._run(workdir, "output", "-json"))
        return loaded if isinstance(loaded, dict) else {}
