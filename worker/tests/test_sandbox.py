"""The sandbox workers: verify, plan and apply, with Terraform and AWS replaced by fakes.

What these prove is the workers' own checks and what they send and store. They do not prove that
real Terraform plans or applies; that needs a throwaway AWS account (sandbox-deployment task
12.1), which has not been run.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from lusiform_common.messages import (
    ApplyFailed,
    ApplyJob,
    ApplyStarted,
    ApplySucceeded,
    PlanFailed,
    PlanJob,
    PlanReady,
    PlanStarted,
    StoredObject,
    VerifyFinished,
    VerifyJob,
    artifact_prefix,
)
from lusiform_common.sandbox import plan_hash, sandbox_prefix, state_key

from app.config import WorkerSettings
from app.jobs import Job, LeaveOnQueue, RetryLater
from app.sandbox.access import AccessDenied, StoreUnavailable
from app.sandbox.handlers import ApplyHandler, PlanHandler, VerifyHandler
from app.sandbox.terraform import (
    AccessConfig,
    SubprocessTerraform,
    TerraformError,
    write_access_config,
)
from tests.test_generation import FakeResults
from tests.test_validation import Store

PARTNER = uuid.uuid4()
PROJECT = uuid.uuid4()
VERSION = uuid.uuid4()
ACCOUNT = "123456789012"
REGION = "us-east-1"
PLAN_ROLE = f"arn:aws:iam::{ACCOUNT}:role/LusiformSandboxPlan"
APPLY_ROLE = f"arn:aws:iam::{ACCOUNT}:role/LusiformSandboxApply"
EXTERNAL_ID = "the-external-id-1234567890"
SECRET = "db-password-hunter2-xyz"
LOCK = b'provider "registry.terraform.io/hashicorp/aws" { version = "5.100.0" }\n'
VARIABLES = {"container_image": "registry.example.com/app:1", "container_port": 8080}
RESULTS_URL = "http://localstack:4566/queue/results"
PREFIX = artifact_prefix(PARTNER, PROJECT, 1)

FILES = {"main.tf": b"terraform {}\n", "modules/x/main.tf": b"# module\n"}
MANIFEST = json.dumps(
    {"files": {p: hashlib.sha256(c).hexdigest() for p, c in sorted(FILES.items())}}
).encode()
MANIFEST_SHA = hashlib.sha256(MANIFEST).hexdigest()

PLAN_DOC = {
    "resource_changes": [
        {
            "address": "aws_db_instance.db",
            "change": {
                "actions": ["create"],
                "before": None,
                "after": {"password": SECRET, "name": "app"},
                "after_sensitive": {"password": True},
            },
        },
        {"address": "aws_vpc.this", "change": {"actions": ["create"], "after": {}}},
        {"address": "aws_s3_bucket.old", "change": {"actions": ["delete"], "after": None}},
    ]
}


class FakeExternals:
    def __init__(self) -> None:
        self.fail = False

    def read(self, partner_id: Any) -> str:
        if self.fail:
            raise StoreUnavailable("x")
        return EXTERNAL_ID


class FakeRoles:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.lands_in = ACCOUNT
        self.allowed_external = EXTERNAL_ID

    def account_of(self, role_arn: str, external_id: str, session_name: str) -> str:
        self.calls.append((role_arn, external_id, session_name))
        if external_id != self.allowed_external:
            raise AccessDenied("no")
        return self.lands_in


class FakeState:
    def __init__(self, serial: int = 0) -> None:
        self.value = serial
        self.fail = False

    def serial(self, key: str) -> int:
        if self.fail:
            raise StoreUnavailable("x")
        return self.value


class FakeTerraform:
    """Records what it was asked to do and what the config file looked like at the time."""

    def __init__(self, access: AccessConfig, log: list[str]) -> None:
        self.access = access
        self.log = log
        self.config_modes: list[int] = []
        self.backend: dict[str, str] = {}
        self.var_file_text = ""
        self.fail_plan = False
        self.fail_apply = False
        self.apply_output = (
            f"aws_db_instance.db: Creating... {SECRET}\n"
            "Apply complete! Resources: 2 added, 0 changed, 1 destroyed.\n"
        )
        self.outputs_doc: dict[str, Any] = {
            "alb_dns_name": {"sensitive": False, "value": "lb.example.com"},
            "db_password": {"sensitive": True, "value": SECRET},
        }

    def _note(self, step: str) -> None:
        self.log.append(step)
        self.config_modes.append(self.access.config_file.stat().st_mode & 0o777)

    def version(self) -> str:
        return "1.10.5"

    def init(self, workdir: Path, *, backend: Any) -> None:
        self._note("init")
        self.backend = dict(backend)
        (workdir / ".terraform.lock.hcl").write_bytes(LOCK)

    def plan(self, workdir: Path, *, destroy: bool, var_file: Path, out: str) -> None:
        self._note("plan-destroy" if destroy else "plan")
        self.var_file_text = var_file.read_text()
        if self.fail_plan:
            raise TerraformError("plan", f"Error: the password {SECRET} is wrong")
        (workdir / out).write_bytes(b"binary plan")

    def show_json(self, workdir: Path, plan_file: str) -> dict[str, Any]:
        self._note("show-json")
        loaded: dict[str, Any] = json.loads(json.dumps(PLAN_DOC))
        return loaded

    def show_text(self, workdir: Path, plan_file: str) -> str:
        self._note("show-text")
        return f"+ aws_db_instance.db password = {SECRET}\n+ aws_vpc.this\n"

    def apply(self, workdir: Path, plan_file: str) -> str:
        self._note(f"apply:{plan_file}")
        if self.fail_apply:
            raise TerraformError("apply", f"Error creating db {SECRET}")
        return self.apply_output

    def outputs(self, workdir: Path) -> dict[str, Any]:
        self._note("outputs")
        return self.outputs_doc


class Rig:
    def __init__(self, role: str = "plan") -> None:
        self.store = Store()
        self.results = FakeResults()
        self.externals = FakeExternals()
        self.roles = FakeRoles()
        self.state = FakeState()
        self.steps: list[str] = []
        self.terraforms: list[FakeTerraform] = []
        self.settings = WorkerSettings(
            job_queue_url="http://x/q",
            artifact_bucket="artifacts",
            state_bucket="state-bucket",
            worker_role=role,  # type: ignore[arg-type]
            retry_backoff_seconds=10,
        )
        self.store.objects[f"{PREFIX}manifest.json"] = MANIFEST
        for path, body in FILES.items():
            self.store.objects[f"{PREFIX}terraform/{path}"] = body

    def _parts(self) -> dict[str, Any]:
        return {
            "externals": self.externals,
            "roles": self.roles,
            "state": self.state,
            "terraform": self._factory,
        }

    def _factory(self, access: AccessConfig) -> FakeTerraform:
        tf = FakeTerraform(access, self.steps)
        self.terraforms.append(tf)
        return tf

    def handler(self, kind: type) -> Any:
        return kind(self.settings, self.store, self.results, RESULTS_URL, **self._parts())

    @property
    def tf(self) -> FakeTerraform:
        return self.terraforms[-1]

    def messages(self) -> list[Any]:
        return self.results.messages()


def envelope(model: Any, receive_count: int = 1) -> Job:
    payload = json.loads(model.model_dump_json())
    return Job(
        type=payload["type"],
        job_id=uuid.UUID(payload["job_id"]),
        payload=payload,
        receive_count=receive_count,
    )


def plan_job(**over: Any) -> PlanJob:
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "partner_id": PARTNER,
        "project_id": PROJECT,
        "version_id": VERSION,
        "version_number": 1,
        "action": "apply",
        "template": "startup",
        "template_version": "1.0.0",
        "region": REGION,
        "account_id": ACCOUNT,
        "role_arn": PLAN_ROLE,
        "manifest_sha256": MANIFEST_SHA,
        "variables": VARIABLES,
    }
    values.update(over)
    return PlanJob(**values)


def expected_hash(serial: int, **over: Any) -> str:
    values: dict[str, Any] = {
        "manifest_sha256": MANIFEST_SHA,
        "variables": VARIABLES,
        "lock_sha256": hashlib.sha256(LOCK).hexdigest(),
        "state_serial": serial,
        "account_id": ACCOUNT,
        "region": REGION,
        "terraform_version": "1.10.5",
    }
    values.update(over)
    return plan_hash(**values)


# --- verify ------------------------------------------------------------------------------------


def verify_job(role: str = "plan", **over: Any) -> VerifyJob:
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "partner_id": PARTNER,
        "role": role,
        "account_id": ACCOUNT,
        "role_arn": PLAN_ROLE if role == "plan" else APPLY_ROLE,
        "region": REGION,
    }
    values.update(over)
    return VerifyJob(**values)


@pytest.mark.parametrize("role", ["plan", "apply"])
def test_verify_succeeds_when_the_role_lands_in_the_account(role: str) -> None:
    rig = Rig(role)
    rig.handler(VerifyHandler)(envelope(verify_job(role)))
    (message,) = rig.messages()
    assert isinstance(message, VerifyFinished) and message.ok and message.role == role
    arn, external_id, session = rig.roles.calls[0]
    assert external_id == EXTERNAL_ID
    assert session.startswith(f"lusiform-{role}-")  # matches the trust policy's session condition


def test_verify_fails_with_the_wrong_external_id_and_does_not_reveal_it() -> None:
    rig = Rig()
    rig.roles.allowed_external = "something-else"
    rig.handler(VerifyHandler)(envelope(verify_job()))
    (message,) = rig.messages()
    assert not message.ok
    assert EXTERNAL_ID not in rig.results.bodies[0]


def test_verify_fails_when_the_role_is_in_a_different_account() -> None:
    rig = Rig()
    rig.roles.lands_in = "999999999999"
    rig.handler(VerifyHandler)(envelope(verify_job()))
    assert not rig.messages()[0].ok
    other = verify_job(role_arn="arn:aws:iam::999999999999:role/LusiformSandboxPlan")
    rig2 = Rig()
    rig2.handler(VerifyHandler)(envelope(other))
    assert not rig2.messages()[0].ok
    assert rig2.roles.calls == []  # never even assumed


def test_verify_retries_when_secrets_manager_is_unavailable_and_reports_on_the_last_try() -> None:
    rig = Rig()
    rig.externals.fail = True
    with pytest.raises(RetryLater):
        rig.handler(VerifyHandler)(envelope(verify_job(), receive_count=1))
    with pytest.raises(LeaveOnQueue):
        rig.handler(VerifyHandler)(envelope(verify_job(), receive_count=3))
    assert not rig.messages()[-1].ok


# --- plan --------------------------------------------------------------------------------------


def run_plan(rig: Rig, **over: Any) -> tuple[PlanJob, list[Any]]:
    job = plan_job(**over)
    rig.handler(PlanHandler)(envelope(job))
    return job, rig.messages()


def ready_of(messages: list[Any]) -> PlanReady:
    assert isinstance(messages[0], PlanStarted)
    assert isinstance(messages[-1], PlanReady), messages[-1]
    return messages[-1]


def test_a_plan_stores_the_plan_and_reports_the_hash_serial_and_counts() -> None:
    rig = Rig()
    rig.state.value = 7
    job, messages = run_plan(rig)
    ready = ready_of(messages)
    assert ready.state_serial == 7
    assert ready.plan_hash == expected_hash(7)
    assert (ready.counts.add, ready.counts.change, ready.counts.destroy) == (2, 0, 1)
    assert ready.terraform_version == "1.10.5"
    out = sandbox_prefix(PARTNER, PROJECT, 1, job.job_id)
    assert {ready.plan_file.key, ready.plan_text.key, ready.plan_json.key} == {
        f"{out}tfplan",
        f"{out}plan.txt",
        f"{out}plan.json",
    }
    assert ready.plan_file.sha256 == hashlib.sha256(b"binary plan").hexdigest()
    assert rig.steps[:3] == ["init", "plan", "show-json"]


def test_the_plan_is_made_with_the_plan_role_and_the_state_bucket() -> None:
    rig = Rig()
    job, _ = run_plan(rig)
    assert rig.roles.calls[0][0] == PLAN_ROLE
    assert rig.roles.calls[0][2].startswith("lusiform-plan-")
    assert rig.tf.backend == {
        "bucket": "state-bucket",
        "key": state_key(PARTNER, PROJECT, 1),
        "region": REGION,
        "profile": "state",
    }
    assert json.loads(rig.tf.var_file_text) == VARIABLES


def test_secrets_never_reach_the_stored_plan_files_or_the_messages() -> None:
    rig = Rig()
    job, messages = run_plan(rig)
    out = sandbox_prefix(PARTNER, PROJECT, 1, job.job_id)
    for name in ("plan.txt", "plan.json"):
        body = rig.store.objects[f"{out}{name}"].decode()
        assert SECRET not in body
        assert "(sensitive value)" in body
    assert all(SECRET not in b and EXTERNAL_ID not in b for b in rig.results.bodies)


def test_the_partner_config_is_private_and_removed_afterwards() -> None:
    rig = Rig()
    run_plan(rig)
    assert set(rig.tf.config_modes) == {0o600}
    assert not rig.tf.access.config_file.exists()


def test_the_same_inputs_give_the_same_hash_and_each_input_changes_it() -> None:
    first = ready_of(run_plan(Rig())[1]).plan_hash
    assert ready_of(run_plan(Rig())[1]).plan_hash == first
    other_serial = Rig()
    other_serial.state.value = 1
    assert ready_of(run_plan(other_serial)[1]).plan_hash != first
    other_vars = ready_of(run_plan(Rig(), variables={**VARIABLES, "container_port": 9090})[1])
    assert other_vars.plan_hash != first


def test_a_destroy_plan_is_run_with_destroy() -> None:
    rig = Rig()
    run_plan(rig, action="destroy")
    assert "plan-destroy" in rig.steps


def test_a_manifest_that_does_not_match_the_job_stops_the_plan_before_terraform() -> None:
    rig = Rig()
    _, messages = run_plan(rig, manifest_sha256="0" * 64)
    assert isinstance(messages[-1], PlanFailed) and messages[-1].code == "MANIFEST_MISMATCH"
    assert rig.terraforms == []


def test_a_file_that_differs_from_the_manifest_stops_the_plan() -> None:
    rig = Rig()
    rig.store.objects[f"{PREFIX}terraform/main.tf"] = b"# edited\n"
    _, messages = run_plan(rig)
    assert messages[-1].code == "FILES_MODIFIED"
    assert rig.steps == []


@pytest.mark.parametrize("path", ["../escape.tf", "/abs.tf", "a/../../b.tf", ".hidden"])
def test_a_manifest_path_that_leaves_the_project_is_refused(path: str) -> None:
    rig = Rig()
    manifest = json.dumps({"files": {path: hashlib.sha256(b"x").hexdigest()}}).encode()
    rig.store.objects[f"{PREFIX}manifest.json"] = manifest
    _, messages = run_plan(rig, manifest_sha256=hashlib.sha256(manifest).hexdigest())
    assert messages[-1].code == "MANIFEST_MISMATCH"
    assert rig.steps == []


def test_a_role_in_another_account_stops_the_plan() -> None:
    rig = Rig()
    rig.roles.lands_in = "999999999999"
    _, messages = run_plan(rig)
    assert messages[-1].code == "WRONG_ACCOUNT"
    assert rig.steps == []


def test_a_failed_assume_role_is_reported_without_detail() -> None:
    rig = Rig()
    rig.roles.allowed_external = "other"
    _, messages = run_plan(rig)
    assert messages[-1].code == "ASSUME_ROLE_FAILED"


def test_a_terraform_error_is_reported_without_terraforms_text() -> None:
    rig2 = Rig()

    def factory(access: AccessConfig) -> FakeTerraform:
        tf = FakeTerraform(access, rig2.steps)
        tf.fail_plan = True
        rig2.terraforms.append(tf)
        return tf

    rig2._factory = factory  # type: ignore[method-assign]
    _, messages = run_plan(rig2)
    assert messages[-1].code == "PLAN_FAILED"
    assert SECRET not in rig2.results.bodies[-1]
    assert not any(SECRET.encode() in b for b in rig2.store.objects.values())


def test_a_storage_outage_retries_then_reports_on_the_last_delivery() -> None:
    rig = Rig()
    rig.state.fail = True
    job = plan_job()
    with pytest.raises(RetryLater):
        rig.handler(PlanHandler)(envelope(job, receive_count=1))
    with pytest.raises(LeaveOnQueue):
        rig.handler(PlanHandler)(envelope(job, receive_count=3))
    assert isinstance(rig.messages()[-1], PlanFailed)


def test_a_malformed_plan_job_is_reported_not_run() -> None:
    rig = Rig()
    rig.handler(PlanHandler)(Job(type="plan", job_id=uuid.uuid4(), payload={"type": "plan"}))
    assert rig.messages()[-1].code == "INVALID_JOB"
    assert rig.steps == []


# --- apply -------------------------------------------------------------------------------------


def apply_job(serial: int = 4, **over: Any) -> ApplyJob:
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "plan_id": uuid.uuid4(),
        "partner_id": PARTNER,
        "project_id": PROJECT,
        "version_id": VERSION,
        "version_number": 1,
        "action": "apply",
        "template": "startup",
        "template_version": "1.0.0",
        "region": REGION,
        "account_id": ACCOUNT,
        "role_arn": APPLY_ROLE,
        "manifest_sha256": MANIFEST_SHA,
        "variables": VARIABLES,
        "approved_plan_hash": expected_hash(serial),
        "state_serial": serial,
        "plan_file": StoredObject(
            key="placeholder", sha256=hashlib.sha256(b"binary plan").hexdigest()
        ),
    }
    values.update(over)
    job = ApplyJob(**values)
    return job.model_copy(
        update={
            "plan_file": StoredObject(
                key=f"{sandbox_prefix(PARTNER, PROJECT, 1, job.plan_id)}tfplan",
                sha256=job.plan_file.sha256,
            )
        }
    )


def run_apply(rig: Rig, job: ApplyJob | None = None) -> tuple[ApplyJob, list[Any]]:
    job = job or apply_job()
    rig.store.objects[job.plan_file.key] = b"binary plan"
    rig.state.value = job.state_serial if rig.state.value == 0 else rig.state.value
    rig.handler(ApplyHandler)(envelope(job))
    return job, rig.messages()


def test_an_approved_plan_is_applied_from_the_saved_file_and_reports_results() -> None:
    rig = Rig("apply")
    rig.state.value = 4
    job, messages = run_apply(rig)
    assert isinstance(messages[0], ApplyStarted)
    done = messages[-1]
    assert isinstance(done, ApplySucceeded), done
    assert "apply:tfplan" in rig.steps  # the saved plan file, nothing else
    assert (done.counts.added, done.counts.changed, done.counts.destroyed) == (2, 0, 1)
    assert done.outputs == {"alb_dns_name": "lb.example.com"}  # the sensitive output is dropped
    assert rig.roles.calls[0][0] == APPLY_ROLE
    assert rig.roles.calls[0][2].startswith("lusiform-apply-")


def test_secrets_are_scrubbed_from_the_stored_log_the_messages_and_the_outputs() -> None:
    rig = Rig("apply")
    job, messages = run_apply(rig)
    log_key = f"{sandbox_prefix(PARTNER, PROJECT, 1, job.plan_id)}apply.log"
    stored = rig.store.objects[log_key].decode()
    assert SECRET not in stored and "(sensitive value)" in stored
    assert all(SECRET not in b for b in rig.results.bodies)
    assert not any(SECRET.encode() in v for v in rig.store.objects.values())


def test_the_worker_refuses_a_hash_that_is_not_the_approved_one_even_if_the_api_is_bypassed() -> (
    None
):
    rig = Rig("apply")
    _, messages = run_apply(rig, apply_job(approved_plan_hash="e" * 64))
    assert messages[-1].code == "PLAN_MISMATCH"
    assert not any(s.startswith("apply") for s in rig.steps)


def test_the_hash_covers_the_variables_the_worker_is_given() -> None:
    rig = Rig("apply")
    job = apply_job(variables={**VARIABLES, "container_image": "evil.example.com/x:1"})
    _, messages = run_apply(rig, job)
    assert messages[-1].code == "PLAN_MISMATCH"
    assert not any(s.startswith("apply") for s in rig.steps)


def test_the_worker_refuses_when_the_state_serial_changed() -> None:
    rig = Rig("apply")
    rig.state.value = 5  # the plan was made against 4
    _, messages = run_apply(rig, apply_job(serial=4))
    assert messages[-1].code == "STATE_CHANGED"
    assert not any(s.startswith("apply") for s in rig.steps)


def test_the_worker_refuses_a_saved_plan_file_that_was_changed() -> None:
    rig = Rig("apply")
    job = apply_job()
    rig.store.objects[job.plan_file.key] = b"tampered plan"
    rig.state.value = 4
    rig.handler(ApplyHandler)(envelope(job))
    assert rig.messages()[-1].code == "PLAN_MISMATCH"
    assert not any(s.startswith("apply") for s in rig.steps)


def test_the_worker_only_reaches_the_onboarded_account() -> None:
    rig = Rig("apply")
    rig.roles.lands_in = "999999999999"
    _, messages = run_apply(rig)
    assert messages[-1].code == "WRONG_ACCOUNT"
    assert rig.steps == []
    rig2 = Rig("apply")
    other = apply_job(role_arn="arn:aws:iam::999999999999:role/LusiformSandboxApply")
    _, messages = run_apply(rig2, other)
    assert messages[-1].code == "WRONG_ACCOUNT"
    assert rig2.roles.calls == []


def test_a_failed_apply_keeps_a_scrubbed_log_and_sends_no_terraform_text() -> None:
    rig = Rig("apply")
    job = apply_job()
    rig.store.objects[job.plan_file.key] = b"binary plan"
    rig.state.value = 4

    def factory(access: AccessConfig) -> FakeTerraform:
        tf = FakeTerraform(access, rig.steps)
        tf.fail_apply = True
        rig.terraforms.append(tf)
        return tf

    rig._factory = factory  # type: ignore[method-assign]
    rig.handler(ApplyHandler)(envelope(job))
    failed = rig.messages()[-1]
    assert isinstance(failed, ApplyFailed) and failed.code == "APPLY_FAILED"
    assert failed.log is not None
    assert SECRET not in rig.store.objects[failed.log.key].decode()
    assert all(SECRET not in b for b in rig.results.bodies)


def test_an_apply_is_never_retried_after_a_service_outage() -> None:
    rig = Rig("apply")
    rig.state.fail = True
    job = apply_job()
    rig.store.objects[job.plan_file.key] = b"binary plan"
    rig.handler(ApplyHandler)(envelope(job))  # no RetryLater, no LeaveOnQueue
    failed = rig.messages()[-1]
    assert isinstance(failed, ApplyFailed) and failed.code == "UNAVAILABLE"
    assert not any(s.startswith("apply") for s in rig.steps)


def test_a_destroy_job_is_applied_the_same_way() -> None:
    rig = Rig("apply")
    job = apply_job(action="destroy")
    rig.store.objects[job.plan_file.key] = b"binary plan"
    rig.state.value = 4
    rig.handler(ApplyHandler)(envelope(job))
    assert isinstance(rig.messages()[-1], ApplySucceeded)


# --- roles and the real runner -----------------------------------------------------------------


def test_each_worker_role_handles_only_its_own_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    from app.main import build_handlers

    class Anything:
        def __getattr__(self, _: str) -> Any:
            return lambda *a, **k: None

    monkeypatch.setattr(boto3, "client", lambda *a, **k: Anything())
    for role, expected in (("plan", {"verify", "plan"}), ("apply", {"verify", "apply"})):
        settings = WorkerSettings(
            job_queue_url="http://x/q",
            result_queue_url="http://x/r",
            artifact_bucket="a",
            state_bucket="s",
            worker_role=role,  # type: ignore[arg-type]
        )
        assert set(build_handlers(settings, Anything())) == expected


def test_the_access_config_names_the_role_external_id_and_session(tmp_path: Path) -> None:
    access = write_access_config(
        tmp_path,
        role_arn=PLAN_ROLE,
        external_id=EXTERNAL_ID,
        session_name="lusiform-plan-ab",
        region=REGION,
    )
    text = access.config_file.read_text()
    assert f"role_arn = {PLAN_ROLE}" in text and f"external_id = {EXTERNAL_ID}" in text
    assert "credential_source = EcsContainer" in text
    assert access.config_file.stat().st_mode & 0o777 == 0o600


def test_the_real_runner_never_auto_approves_and_never_passes_aws_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        seen.append((command, kwargs["env"]))
        return subprocess.CompletedProcess(
            command, 0, stdout='{"terraform_version": "1.10.5"}', stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "shh")
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/credentials/x")
    access = write_access_config(
        tmp_path,
        role_arn=PLAN_ROLE,
        external_id=EXTERNAL_ID,
        session_name="lusiform-plan-ab",
        region=REGION,
    )
    tf = SubprocessTerraform(access)
    tf.init(tmp_path, backend={"bucket": "b", "key": "k", "region": REGION, "profile": "state"})
    tf.plan(tmp_path, destroy=True, var_file=tmp_path / "v.json", out="tfplan")
    tf.apply(tmp_path, "tfplan")
    tf.version()
    commands = [c for c, _ in seen]
    assert all("-auto-approve" not in c for c in commands)
    assert [c[1] for c in commands if c[1] == "apply"] == ["apply"]
    assert commands[2][-1] == "tfplan"  # applies the saved file
    for _, env in seen:
        assert "AWS_ACCESS_KEY_ID" not in env and "AWS_SECRET_ACCESS_KEY" not in env
        assert env["AWS_PROFILE"] == "partner"
        assert env["AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"] == "/v2/credentials/x"
        assert env["AWS_CONFIG_FILE"] == str(access.config_file)
        assert "TF_LOG" not in env


def test_a_timed_out_command_is_reported_as_timed_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_run(command: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    access = write_access_config(
        tmp_path, role_arn=PLAN_ROLE, external_id=EXTERNAL_ID, session_name="s", region=REGION
    )
    with pytest.raises(TerraformError) as caught:
        SubprocessTerraform(access).apply(tmp_path, "tfplan")
    assert caught.value.timed_out
    assert os.environ.get("TF_LOG") is None
