"""The `verify`, `plan` and `apply` job handlers.

What each worker refuses to trust, and checks for itself:

- the role ARN belongs to the account the job names, and assuming it (with the external id read
  from Secrets Manager) lands in that account (`WRONG_ACCOUNT`);
- every project file hashes to the manifest, and the manifest to the job's `manifest_sha256`;
- (apply) the plan hash, recomputed from files it fetched and a lock file it created itself,
  equals the hash the approval names (`PLAN_MISMATCH`), and the saved plan file is the one the
  plan worker hashed;
- (apply) the state serial in the state bucket still equals the serial the plan was made against
  (`STATE_CHANGED`). There is no switch that skips these checks, and they run again here whatever
  the API did.

Terraform output is scrubbed before it is stored or sent: the secrets found in the plan's
sensitive values are removed from the text and the run log, sensitive outputs are dropped.
Terraform's own error text is never sent in a message; messages are fixed sentences.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from lusiform_common import get_logger
from lusiform_common.messages import (
    ApplyCounts,
    ApplyFailed,
    ApplyJob,
    ApplyStarted,
    ApplySucceeded,
    PlanCounts,
    PlanFailed,
    PlanJob,
    PlanReady,
    PlanStarted,
    StoredObject,
    VerifyFinished,
    VerifyJob,
    artifact_prefix,
)
from lusiform_common.sandbox import (
    APPLY_LOG,
    PLAN_FILE,
    PLAN_JSON,
    PLAN_TEXT,
    canonical_json,
    non_sensitive_outputs,
    parse_role_arn,
    plan_hash,
    redact_plan_json,
    sandbox_prefix,
    scrub_text,
    state_key,
)
from pydantic import BaseModel, ValidationError

from app.config import WorkerSettings
from app.job_errors import JobFailure, TransientError, retry_or_give_up
from app.jobs import Job
from app.object_io import ObjectIO, ObjectStore
from app.sandbox.access import (
    AccessDenied,
    ExternalIds,
    RoleChecker,
    StateSerial,
    StoreUnavailable,
)
from app.sandbox.terraform import (
    AccessConfig,
    TerraformError,
    TerraformRunner,
    backend_config,
    write_access_config,
)

log = get_logger("worker.sandbox")

VERIFY = "verify"
PLAN = "plan"
APPLY = "apply"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
MAX_FILES = 500
LOCK_FILE = ".terraform.lock.hcl"

TerraformFactory = Callable[[AccessConfig], TerraformRunner]


class ResultQueue(Protocol):
    def send_message(self, **kwargs: Any) -> Any: ...


class _Base:
    session_prefix = "lusiform-plan-"

    def __init__(
        self,
        settings: WorkerSettings,
        store: ObjectStore,
        results: ResultQueue,
        results_queue_url: str,
        *,
        externals: ExternalIds,
        roles: RoleChecker,
        state: StateSerial,
        terraform: TerraformFactory,
    ) -> None:
        if not settings.artifact_bucket:
            raise ValueError("ARTIFACT_BUCKET is required")
        self._settings = settings
        self._io = ObjectIO(store, settings.artifact_bucket)
        self._results = results
        self._results_url = results_queue_url
        self._externals = externals
        self._roles = roles
        self._state = state
        self._terraform = terraform

    def _publish(self, message: BaseModel) -> None:
        self._results.send_message(
            QueueUrl=self._results_url, MessageBody=message.model_dump_json()
        )

    # -- shared checks ------------------------------------------------------------------------

    def _reach(self, partner_id: Any, role_arn: str, account_id: str, session: str) -> str:
        """Check the role belongs to the account, assume it, and confirm where it lands.
        Returns the external id for the Terraform profile."""
        parsed = parse_role_arn(role_arn)
        if parsed is None or parsed[0] != account_id:
            raise JobFailure("WRONG_ACCOUNT", "The role does not belong to the sandbox account.")
        try:
            external_id = self._externals.read(partner_id)
        except StoreUnavailable:
            raise TransientError from None
        try:
            reached = self._roles.account_of(role_arn, external_id, session)
        except AccessDenied:
            raise JobFailure(
                "ASSUME_ROLE_FAILED", "The sandbox role could not be assumed."
            ) from None
        if reached != account_id:
            raise JobFailure("WRONG_ACCOUNT", "The role is in a different account.")
        return external_id

    def _project(self, prefix: str, manifest_sha256: str, into: Path) -> None:
        manifest = self._io.get(f"{prefix}manifest.json")
        if hashlib.sha256(manifest).hexdigest() != manifest_sha256:
            raise JobFailure("MANIFEST_MISMATCH", "The stored project does not match the plan.")
        try:
            listed = json.loads(manifest)["files"]
            if not isinstance(listed, dict) or not 0 < len(listed) <= MAX_FILES:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise JobFailure("MANIFEST_MISMATCH", "The stored manifest is not valid.") from None
        root = into.resolve()
        for path, expected in sorted(listed.items()):
            if (
                not isinstance(path, str)
                or ".." in path
                or not _SAFE_PATH.fullmatch(path)
                or not isinstance(expected, str)
            ):
                raise JobFailure("MANIFEST_MISMATCH", "The stored manifest is not valid.")
            content = self._io.get(f"{prefix}terraform/{path}")
            if hashlib.sha256(content).hexdigest() != expected:
                raise JobFailure("FILES_MODIFIED", "A project file does not match its hash.")
            target = (root / path).resolve()
            if not target.is_relative_to(root):
                raise JobFailure("MANIFEST_MISMATCH", "The stored manifest is not valid.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    @staticmethod
    def _lock_sha(project: Path) -> str:
        lock = project / LOCK_FILE
        return hashlib.sha256(lock.read_bytes() if lock.exists() else b"").hexdigest()

    def _state_key(self, request: PlanJob | ApplyJob) -> str:
        return state_key(request.partner_id, request.project_id, request.version_number)

    def _backend(self, request: PlanJob | ApplyJob) -> dict[str, str]:
        if not self._settings.state_bucket:
            raise JobFailure("NOT_CONFIGURED", "The state bucket is not configured.")
        return backend_config(self._settings.state_bucket, self._state_key(request), request.region)

    def _serial(self, key: str) -> int:
        try:
            return self._state.serial(key)
        except StoreUnavailable:
            raise TransientError from None


class VerifyHandler(_Base):
    def __call__(self, job: Job) -> None:
        try:
            request = VerifyJob.model_validate(dict(job.payload))
        except ValidationError:
            log.warning("malformed verify job", job_id=str(job.job_id))
            return
        self.session_prefix = f"lusiform-{request.role}-"
        ok, reason = True, None
        try:
            self._reach(
                request.partner_id,
                request.role_arn,
                request.account_id,
                f"{self.session_prefix}verify",
            )
        except JobFailure as failure:
            ok, reason = False, failure.message
        except TransientError:
            retry_or_give_up(
                job,
                self._settings,
                give_up=lambda: self._publish(
                    VerifyFinished(
                        job_id=request.job_id,
                        role=request.role,
                        ok=False,
                        reason="The setup could not be checked right now.",
                    )
                ),
            )
            return
        self._publish(
            VerifyFinished(job_id=request.job_id, role=request.role, ok=ok, reason=reason)
        )
        log.info("verification done", job_id=str(request.job_id), role=request.role, ok=ok)


class PlanHandler(_Base):
    session_prefix = "lusiform-plan-"

    def __call__(self, job: Job) -> None:
        try:
            request = PlanJob.model_validate(dict(job.payload))
        except ValidationError:
            self._publish(
                PlanFailed(
                    job_id=job.job_id, code="INVALID_JOB", message="The plan request was malformed."
                )
            )
            return
        self._publish(PlanStarted(job_id=request.job_id))
        try:
            ready = self._plan(request)
        except JobFailure as failure:
            log.warning("plan failed", job_id=str(request.job_id), code=failure.code)
            self._publish(
                PlanFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except TransientError:
            retry_or_give_up(
                job,
                self._settings,
                give_up=lambda: self._publish(
                    PlanFailed(
                        job_id=request.job_id,
                        code="UNAVAILABLE",
                        message="A service was unavailable. Run the plan again.",
                    )
                ),
            )
            return
        except TerraformError as exc:
            # Terraform's text can hold resource values: it is not sent, stored or logged.
            log.warning("terraform plan failed", job_id=str(request.job_id), step=exc.command)
            self._publish(
                PlanFailed(
                    job_id=request.job_id,
                    code="TIMED_OUT" if exc.timed_out else "PLAN_FAILED",
                    message="Terraform could not produce a plan for the sandbox.",
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("plan crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                PlanFailed(
                    job_id=request.job_id,
                    code="INTERNAL_ERROR",
                    message="The plan failed unexpectedly. Run it again.",
                )
            )
            return
        self._publish(ready)

    def _plan(self, request: PlanJob) -> PlanReady:
        external_id = self._reach(
            request.partner_id,
            request.role_arn,
            request.account_id,
            f"{self.session_prefix}{str(request.job_id)[:8]}",
        )
        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)
        out = sandbox_prefix(
            request.partner_id, request.project_id, request.version_number, request.job_id
        )
        backend = self._backend(request)
        with tempfile.TemporaryDirectory(prefix="lusiform-plan-") as scratch:
            folder = Path(scratch)
            project = folder / "project"
            project.mkdir()
            access = write_access_config(
                folder,
                role_arn=request.role_arn,
                external_id=external_id,
                session_name=f"{self.session_prefix}{str(request.job_id)[:8]}",
                region=request.region,
            )
            self._project(prefix, request.manifest_sha256, project)
            var_file = folder / "variables.tfvars.json"
            var_file.write_text(canonical_json(dict(request.variables)))
            tf = self._terraform(access)
            tf.init(project, backend=backend)
            version = tf.version()
            lock_sha = self._lock_sha(project)
            serial = self._serial(self._state_key(request))
            tf.plan(project, destroy=request.action == "destroy", var_file=var_file, out=PLAN_FILE)
            document, secrets = redact_plan_json(tf.show_json(project, PLAN_FILE))
            text = scrub_text(tf.show_text(project, PLAN_FILE), secrets).encode()
            plan_json = (json.dumps(document, sort_keys=True, indent=2) + "\n").encode()
            plan_bytes = (project / PLAN_FILE).read_bytes()

        digest = plan_hash(
            manifest_sha256=request.manifest_sha256,
            variables=dict(request.variables),
            lock_sha256=lock_sha,
            state_serial=serial,
            account_id=request.account_id,
            region=request.region,
            terraform_version=version,
        )
        stored = {}
        for name, body, content_type in (
            (PLAN_FILE, plan_bytes, "application/octet-stream"),
            (PLAN_TEXT, text, "text/plain"),
            (PLAN_JSON, plan_json, "application/json"),
        ):
            self._io.put(f"{out}{name}", body, content_type)
            stored[name] = StoredObject(key=f"{out}{name}", sha256=hashlib.sha256(body).hexdigest())
        return PlanReady(
            job_id=request.job_id,
            plan_hash=digest,
            state_serial=serial,
            counts=_plan_counts(document),
            terraform_version=version,
            plan_file=stored[PLAN_FILE],
            plan_text=stored[PLAN_TEXT],
            plan_json=stored[PLAN_JSON],
        )


def _plan_counts(document: dict[str, Any]) -> PlanCounts:
    """Resources added, changed and removed. A replacement counts as one of each."""
    add = change = destroy = 0
    for item in document.get("resource_changes", []):
        actions = item.get("change", {}).get("actions", [])
        if actions == ["create"]:
            add += 1
        elif actions == ["delete"]:
            destroy += 1
        elif actions == ["update"]:
            change += 1
        elif sorted(actions) == ["create", "delete"]:
            add += 1
            destroy += 1
    return PlanCounts(add=add, change=change, destroy=destroy)


class ApplyHandler(_Base):
    session_prefix = "lusiform-apply-"

    def __call__(self, job: Job) -> None:
        try:
            request = ApplyJob.model_validate(dict(job.payload))
        except ValidationError:
            self._publish(
                ApplyFailed(
                    job_id=job.job_id,
                    code="INVALID_JOB",
                    message="The apply request was malformed.",
                )
            )
            return
        folder = sandbox_prefix(
            request.partner_id, request.project_id, request.version_number, request.plan_id
        )
        log_key = f"{folder}{APPLY_LOG}"
        self._publish(ApplyStarted(job_id=request.job_id))
        try:
            done = self._apply(request, log_key)
        except JobFailure as failure:
            log.warning("apply refused", job_id=str(request.job_id), code=failure.code)
            self._publish(
                ApplyFailed(job_id=request.job_id, code=failure.code, message=failure.message)
            )
            return
        except _RunFailed as failed:
            log.warning("apply failed", job_id=str(request.job_id))
            self._publish(
                ApplyFailed(
                    job_id=request.job_id,
                    code="TIMED_OUT" if failed.timed_out else "APPLY_FAILED",
                    message="Terraform stopped before finishing. The log shows how far it got."
                    if failed.stored
                    else "Terraform stopped before finishing.",
                    log=failed.stored,
                )
            )
            return
        except (TransientError, StoreUnavailable):
            # An apply is never retried by the queue; ask for a new plan instead.
            self._publish(
                ApplyFailed(
                    job_id=request.job_id,
                    code="UNAVAILABLE",
                    message="A service was unavailable. Nothing was applied. Run a new plan.",
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - report it, never leave the consultant waiting
            log.error("apply crashed", job_id=str(request.job_id), error=type(exc).__name__)
            self._publish(
                ApplyFailed(
                    job_id=request.job_id,
                    code="INTERNAL_ERROR",
                    message="The apply stopped unexpectedly. Check the sandbox and run a new plan.",
                )
            )
            return
        self._publish(done)

    def _apply(self, request: ApplyJob, log_key: str) -> ApplySucceeded:
        external_id = self._reach(
            request.partner_id,
            request.role_arn,
            request.account_id,
            f"{self.session_prefix}{str(request.job_id)[:8]}",
        )
        prefix = artifact_prefix(request.partner_id, request.project_id, request.version_number)
        backend = self._backend(request)
        with tempfile.TemporaryDirectory(prefix="lusiform-apply-") as scratch:
            folder = Path(scratch)
            project = folder / "project"
            project.mkdir()
            access = write_access_config(
                folder,
                role_arn=request.role_arn,
                external_id=external_id,
                session_name=f"{self.session_prefix}{str(request.job_id)[:8]}",
                region=request.region,
            )
            self._project(prefix, request.manifest_sha256, project)
            tf = self._terraform(access)
            tf.init(project, backend=backend)

            # 1. The hash the approval names must be the hash of what we are about to run.
            recomputed = plan_hash(
                manifest_sha256=request.manifest_sha256,
                variables=dict(request.variables),
                lock_sha256=self._lock_sha(project),
                state_serial=request.state_serial,
                account_id=request.account_id,
                region=request.region,
                terraform_version=tf.version(),
            )
            if recomputed != request.approved_plan_hash:
                raise JobFailure(
                    "PLAN_MISMATCH", "The plan is not the one that was approved. Run a new plan."
                )
            # 2. The sandbox must be exactly as the plan saw it.
            observed = self._serial(self._state_key(request))
            if observed != request.state_serial:
                raise JobFailure(
                    "STATE_CHANGED", "The sandbox changed since the plan was made. Run a new plan."
                )
            # 3. The saved plan file must be the one the plan worker hashed.
            plan_bytes = self._io.get(request.plan_file.key, limit=50_000_000)
            if hashlib.sha256(plan_bytes).hexdigest() != request.plan_file.sha256:
                raise JobFailure(
                    "PLAN_MISMATCH", "The saved plan file was changed. Run a new plan."
                )
            (project / PLAN_FILE).write_bytes(plan_bytes)

            _, secrets = redact_plan_json(tf.show_json(project, PLAN_FILE))
            try:
                output = tf.apply(project, PLAN_FILE)
            except TerraformError as exc:
                raise _RunFailed(
                    self._store_log(log_key, exc.output, secrets), timed_out=exc.timed_out
                ) from None
            stored = self._store_log(log_key, output, secrets)
            outputs = non_sensitive_outputs(tf.outputs(project))
            serial_after = self._serial(self._state_key(request))
        return ApplySucceeded(
            job_id=request.job_id,
            counts=_apply_counts(output),
            outputs=outputs,
            serial_after=serial_after,
            log=stored,
        )

    def _store_log(self, key: str, text: str, secrets: set[str]) -> StoredObject | None:
        body = scrub_text(text, secrets).encode()
        try:
            self._io.put(key, body, "text/plain")
        except (JobFailure, TransientError):
            return None
        return StoredObject(key=key, sha256=hashlib.sha256(body).hexdigest())


class _RunFailed(Exception):  # noqa: N818 - control flow
    def __init__(self, stored: StoredObject | None, *, timed_out: bool = False) -> None:
        super().__init__("run failed")
        self.stored = stored
        self.timed_out = timed_out


_SUMMARY = re.compile(
    r"Apply complete! Resources: (\d+) added, (\d+) changed, (\d+) destroyed"
    r"|Destroy complete! Resources: (\d+) destroyed"
)


def _apply_counts(output: str) -> ApplyCounts:
    found = _SUMMARY.search(output)
    if found is None:
        return ApplyCounts(added=0, changed=0, destroyed=0)
    if found.group(4) is not None:
        return ApplyCounts(added=0, changed=0, destroyed=int(found.group(4)))
    return ApplyCounts(
        added=int(found.group(1)), changed=int(found.group(2)), destroyed=int(found.group(3))
    )
