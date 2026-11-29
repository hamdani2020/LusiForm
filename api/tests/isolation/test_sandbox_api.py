"""Sandbox deployment through the API: plan, approval, apply, drift and teardown.

AWS is replaced by fakes (the state serial and the external id store), and the workers by the
results they would send. What is checked here is the API's rules, not Terraform.
"""

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from lusiform_common.messages import (
    APPLY_QUEUE,
    PLAN_QUEUE,
    ApplyCounts,
    ApplyFailed,
    ApplyJob,
    ApplyStarted,
    ApplySucceeded,
    PlanCounts,
    PlanFailed,
    PlanJob,
    PlanReady,
    StoredObject,
    VerifyFinished,
)
from lusiform_common.sandbox import PLAN_FILE, PLAN_JSON, PLAN_TEXT, sandbox_prefix
from sqlalchemy import text

from app.config import ApiSettings, get_settings
from app.context import RequestContext
from app.enums import ApprovalPolicy, DeploymentAction, Role
from app.errors import NotAuthorized
from app.results import Applied, apply_result
from app.sandbox import policies, service
from app.sandbox.aws import get_external_ids, get_state_reader
from tests.isolation.test_generation_jobs import rows
from tests.isolation.test_terraform_stage_api import Stage
from tests.isolation.world import World
from tests.test_auth import make_token

HASH = "c" * 64
OTHER = "d" * 64
EXTERNAL_ID = "external-id-for-the-test-only"
BODY = {"container_image": "registry.example.com/app:1.2.3"}


class FakeState:
    def __init__(self) -> None:
        self.value = 0

    def serial(self, partner_id: uuid.UUID, project_id: uuid.UUID, number: int) -> int:
        return self.value


class FakeIds:
    def create(self, partner_id: uuid.UUID) -> str:
        return f"arn:aws:secretsmanager:us-east-1:111111111111:secret:lusiform/{partner_id}/x"

    def read(self, ref: str) -> str:
        return EXTERNAL_ID


class Sandbox(Stage):
    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(world)
        self.state = FakeState()
        world.app.dependency_overrides[get_state_reader] = lambda: self.state
        world.app.dependency_overrides[get_external_ids] = lambda: FakeIds()
        world.app.dependency_overrides[get_settings] = lambda: ApiSettings(
            plan_worker_role_arn="arn:aws:iam::111111111111:role/lusiform-plan-worker",
            apply_worker_role_arn="arn:aws:iam::111111111111:role/lusiform-apply-worker",
        )
        # The seeded template has a random version; the vendored policy is for 1.0.0.
        real = policies.apply_documents
        monkeypatch.setattr(
            policies,
            "apply_documents",
            lambda template, version: real(template, "1.0.0" if version != "9.9.9" else version),
        )
        self.consultant = world.a[Role.CONSULTANT].headers
        self.admin = world.a[Role.PARTNER_ADMIN].headers

    # -- setup steps --------------------------------------------------------------------------

    def ready_version(self) -> None:
        self.generate()
        self.validate()

    def verified_account(self) -> None:
        with self.world.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE sandbox_accounts SET status = 'verified',"
                    " plan_role_status = 'verified', apply_role_status = 'verified',"
                    " region = 'us-east-1', name = 'sandbox',"
                    " policy_template_version = '1.0.0',"
                    " plan_role_arn = 'arn:aws:iam::123456789012:role/LusiformSandboxPlan',"
                    " role_arn = 'arn:aws:iam::123456789012:role/LusiformSandboxApply'"
                    " WHERE partner_id = :p"
                ),
                {"p": self.world.a.partner_id},
            )

    def post(self, path: str, headers: dict[str, str] | None = None, **kw: Any) -> Any:
        return self.client.post(path, headers=headers or self.consultant, **kw)

    def request_plan(self, **kw: Any) -> Any:
        return self.post(self.url("sandbox/plans"), json=kw or BODY)

    def plan_ready(self, plan_id: str, *, serial: int = 0, plan_hash: str = HASH) -> None:
        prefix = sandbox_prefix(
            self.world.a.partner_id, uuid.UUID(self.pid), self.version["number"], plan_id
        )
        for name, body in (
            (PLAN_FILE, b"plan"),
            (PLAN_TEXT, b"+ aws_vpc.this"),
            (PLAN_JSON, b"{}"),
        ):
            self.s3.objects[f"{prefix}{name}"] = body
        outcome = apply_result(
            self.world.db,
            PlanReady(
                job_id=uuid.UUID(plan_id),
                plan_hash=plan_hash,
                state_serial=serial,
                counts=PlanCounts(add=3, change=0, destroy=0),
                terraform_version="1.10.5",
                plan_file=StoredObject(key=f"{prefix}{PLAN_FILE}", sha256=OTHER),
                plan_text=StoredObject(key=f"{prefix}{PLAN_TEXT}", sha256=OTHER),
                plan_json=StoredObject(key=f"{prefix}{PLAN_JSON}", sha256=OTHER),
            ),
        )
        assert outcome is Applied.APPLIED

    def approve(self, plan_id: str, plan_hash: str = HASH, headers: Any = None) -> Any:
        return self.post(
            f"/api/sandbox/plans/{plan_id}/approvals", headers, json={"plan_hash": plan_hash}
        )

    def apply(self, plan_id: str, headers: Any = None) -> Any:
        return self.post(f"/api/sandbox/plans/{plan_id}/apply", headers)

    def destroy(self, plan_id: str, headers: Any = None) -> Any:
        return self.post(f"/api/sandbox/plans/{plan_id}/destroy", headers)

    def approved_plan(self, serial: int = 0) -> str:
        plan_id: str = self.request_plan().json()["id"]
        self.plan_ready(plan_id, serial=serial)
        self.state.value = serial  # the sandbox is as the plan saw it when it is approved
        assert self.approve(plan_id).status_code == 201
        return plan_id

    def audit(self, *actions: str) -> list[Any]:
        return rows(
            self.world,
            "SELECT action, after_json FROM audit_events WHERE partner_id = :p "
            "AND action = ANY(:a) ORDER BY created_at",
            p=self.world.a.partner_id,
            a=list(actions),
        )

    def outbox(self, queue: str) -> list[dict[str, Any]]:
        found = rows(
            self.world,
            "SELECT payload_json FROM outbox WHERE partner_id = :p AND queue = :q "
            "ORDER BY created_at",
            p=self.world.a.partner_id,
            q=queue,
        )
        return [r.payload_json for r in found]

    def count(self, table: str) -> int:
        n: int = rows(
            self.world,
            f"SELECT count(*) AS n FROM {table} WHERE partner_id = :p",  # noqa: S608
            p=self.world.a.partner_id,
        )[0].n
        return n

    def run_to_live(self) -> str:
        """An apply plan, approved, applied and reported as succeeded. Returns the plan id."""
        plan_id = self.approved_plan()
        assert self.apply(plan_id).status_code == 202
        deployment = uuid.UUID(self.get_plan(plan_id)["deployment"]["id"])
        apply_result(self.world.db, ApplyStarted(job_id=deployment))
        apply_result(
            self.world.db,
            ApplySucceeded(
                job_id=deployment,
                counts=ApplyCounts(added=3, changed=0, destroyed=0),
                outputs={"alb_dns_name": "lb.example.com"},
                serial_after=1,
            ),
        )
        return plan_id

    def get_plan(self, plan_id: str) -> Any:
        got = self.client.get(f"/api/sandbox/plans/{plan_id}", headers=self.consultant)
        assert got.status_code == 200
        return got.json()


@pytest.fixture
def sb(world: World, monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    return Sandbox(world, monkeypatch)


@pytest.fixture
def live(sb: Sandbox) -> Sandbox:
    sb.ready_version()
    sb.verified_account()
    return sb


# --- requesting a plan -------------------------------------------------------------------------


def test_a_plan_needs_a_validated_version(sb: Sandbox) -> None:
    sb.verified_account()
    sb.generate()  # generated but not validated
    got = sb.request_plan()
    assert got.status_code == 409
    assert got.json()["detail"]["code"] == "EXPORT_BLOCKED"
    assert sb.count("deployment_plans") == 1  # only the seeded row


def test_a_plan_needs_a_verified_account(sb: Sandbox) -> None:
    sb.ready_version()
    got = sb.request_plan()
    assert got.status_code == 409
    assert got.json()["detail"]["code"] == "SANDBOX_NOT_VERIFIED"


def test_a_plan_is_queued_for_the_plan_worker_with_the_plan_role(live: Sandbox) -> None:
    got = live.request_plan()
    assert got.status_code == 202
    plan = got.json()
    assert (plan["status"], plan["action"], plan["plan_hash"]) == ("queued", "apply", None)
    assert live.outbox(APPLY_QUEUE) == []
    (message,) = live.outbox(PLAN_QUEUE)
    job = PlanJob.model_validate(message)
    assert str(job.job_id) == plan["id"]
    assert job.role_arn.endswith(":role/LusiformSandboxPlan")
    assert job.variables["container_image"] == BODY["container_image"]
    assert job.variables["deletion_protection"] is False
    assert [a.action for a in live.audit("plan.requested")] == ["plan.requested"]


def test_asking_again_while_a_plan_is_queued_returns_the_same_plan(live: Sandbox) -> None:
    first = live.request_plan().json()["id"]
    assert live.request_plan().json()["id"] == first
    assert len(live.outbox(PLAN_QUEUE)) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"container_image": "bad image with spaces"},
        {"container_image": "registry.example.com/app:1", "health_check_path": "no-slash"},
        {"container_image": "registry.example.com/app:1", "certificate_arn": "not-an-arn"},
        {"container_image": "registry.example.com/app:1", "deletion_protection": True},
        {"container_image": "registry.example.com/app:1", "account_id": "999999999999"},
    ],
)
def test_bad_deploy_settings_are_refused(live: Sandbox, body: dict[str, Any]) -> None:
    got = live.request_plan(**body)
    assert got.status_code in (422,)
    assert live.outbox(PLAN_QUEUE) == []


def test_a_template_the_roles_do_not_cover_is_refused(live: Sandbox) -> None:
    with live.world.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sandbox_accounts SET policy_template_version = '9.9.9' WHERE partner_id=:p"
            ),
            {"p": live.world.a.partner_id},
        )
    got = live.request_plan()
    assert got.status_code == 409
    assert got.json()["detail"]["code"] == "POLICY_OUTDATED"


def test_a_plan_that_fails_is_recorded_and_can_be_asked_again(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    apply_result(
        live.world.db,
        PlanFailed(job_id=uuid.UUID(plan_id), code="ASSUME_ROLE_FAILED", message="no access"),
    )
    assert live.get_plan(plan_id)["status"] == "failed"
    assert live.request_plan().json()["id"] != plan_id


def test_a_plan_result_naming_objects_elsewhere_is_refused(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    elsewhere = StoredObject(key=f"{uuid.uuid4()}/x/v1/sandbox/{plan_id}/tfplan", sha256=OTHER)
    apply_result(
        live.world.db,
        PlanReady(
            job_id=uuid.UUID(plan_id),
            plan_hash=HASH,
            state_serial=0,
            counts=PlanCounts(add=1, change=0, destroy=0),
            terraform_version="1.10.5",
            plan_file=elsewhere,
            plan_text=elsewhere,
            plan_json=elsewhere,
        ),
    )
    assert live.get_plan(plan_id)["status"] == "failed"


def test_a_newer_plan_supersedes_the_older_ready_one(live: Sandbox) -> None:
    first = live.request_plan().json()["id"]
    live.plan_ready(first)
    second = live.request_plan().json()["id"]
    live.plan_ready(second, plan_hash=OTHER)
    assert live.get_plan(first)["status"] == "superseded"
    assert live.get_plan(second)["status"] == "ready"
    # The superseded plan cannot be approved.
    assert live.approve(first).json()["detail"]["code"] == "PLAN_NOT_CURRENT"


def test_a_repeated_plan_result_changes_nothing(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    audits = len(live.audit("plan.ready"))
    prefix = sandbox_prefix(
        live.world.a.partner_id, uuid.UUID(live.pid), live.version["number"], plan_id
    )
    again = PlanReady(
        job_id=uuid.UUID(plan_id),
        plan_hash=OTHER,  # a different hash in a replay must not overwrite the first
        state_serial=5,
        counts=PlanCounts(add=9, change=9, destroy=9),
        terraform_version="1.10.5",
        plan_file=StoredObject(key=f"{prefix}{PLAN_FILE}", sha256=OTHER),
        plan_text=StoredObject(key=f"{prefix}{PLAN_TEXT}", sha256=OTHER),
        plan_json=StoredObject(key=f"{prefix}{PLAN_JSON}", sha256=OTHER),
    )
    assert apply_result(live.world.db, again) is Applied.DUPLICATE
    plan = live.get_plan(plan_id)
    assert (plan["plan_hash"], plan["state_serial"]) == (HASH, 0)
    assert len(live.audit("plan.ready")) == audits


# --- approval ----------------------------------------------------------------------------------


def test_approval_records_the_caller_and_the_plans_own_hash(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    got = live.approve(plan_id)
    assert got.status_code == 201
    approval = got.json()["approval"]
    assert approval["approved_by"] == str(live.world.a[Role.CONSULTANT].ctx.user_id)
    assert approval["plan_hash"] == HASH
    (event,) = live.audit("plan.approved")
    assert event.after_json["plan_hash"] == HASH
    # Approving is not applying.
    assert live.count("deployments") == 0
    assert live.outbox(APPLY_QUEUE) == []


def test_approval_refuses_a_hash_that_is_not_the_plans(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    got = live.approve(plan_id, plan_hash=OTHER)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "HASH_MISMATCH")
    assert live.count("plan_approvals") == 1  # only the seeded one


def test_approval_needs_a_ready_plan(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    got = live.approve(plan_id)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "PLAN_NOT_READY")


def test_a_plan_is_approved_once(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    again = live.approve(plan_id)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "ALREADY_APPROVED")


def test_the_approver_is_the_caller_not_a_field_of_the_request(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    other = str(live.world.a[Role.PARTNER_ADMIN].ctx.user_id)
    got = live.post(
        f"/api/sandbox/plans/{plan_id}/approvals",
        json={"plan_hash": HASH, "approved_by": other},
    )
    assert got.status_code == 422
    assert live.count("plan_approvals") == 1


def test_there_is_no_way_to_revoke_an_approval(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    for method in ("DELETE", "PUT", "PATCH"):
        got = live.client.request(
            method, f"/api/sandbox/plans/{plan_id}/approvals", headers=live.consultant
        )
        assert got.status_code == 405
    with live.world.engine.begin() as conn, pytest.raises(Exception, match="append-only"):
        conn.execute(text("DELETE FROM plan_approvals WHERE plan_id = :i"), {"i": plan_id})


def test_the_agent_cannot_approve_apply_or_destroy(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    agent = RequestContext(
        live.world.a[Role.CONSULTANT].ctx.user_id,
        live.world.a.partner_id,
        frozenset({Role.CONSULTANT}),
        "r",
        via_agent=True,
        auth_time=int(time.time()),
    )
    state = FakeState()
    calls: list[Callable[[Any], Any]] = [
        lambda r: service.approve(r, agent, state, plan_id=uuid.UUID(plan_id), plan_hash=HASH),
        lambda r: service.start_run(
            r, agent, state, plan_id=uuid.UUID(plan_id), action=DeploymentAction.APPLY
        ),
        lambda r: service.start_run(
            r, agent, state, plan_id=uuid.UUID(plan_id), action=DeploymentAction.DESTROY
        ),
    ]
    for call in calls:
        with pytest.raises(NotAuthorized), live.world.db.tenant(agent) as repos:
            call(repos)
    assert live.count("deployments") == 0


def test_the_default_policy_lets_any_consultant_approve_and_partner_admin_only_restricts(
    live: Sandbox,
) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    put = live.client.put(
        "/api/admin/approval-policy",
        headers=live.admin,
        json={"approval_policy": ApprovalPolicy.PARTNER_ADMIN.value},
    )
    assert put.status_code == 200
    assert live.audit("approval_policy.changed")[0].after_json == {
        "approval_policy": "partner_admin"
    }
    assert live.approve(plan_id).status_code == 403  # consultant
    assert live.approve(plan_id, headers=live.admin).status_code == 201
    # A consultant cannot change the policy.
    denied = live.client.put(
        "/api/admin/approval-policy",
        headers=live.consultant,
        json={"approval_policy": "any_consultant"},
    )
    assert denied.status_code == 403


def test_a_platform_operator_cannot_approve(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    assert (
        live.approve(plan_id, headers=live.world.a[Role.PLATFORM_OPERATOR].headers).status_code
        == 403
    )


# --- apply -------------------------------------------------------------------------------------


def test_apply_needs_an_approval(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    got = live.apply(plan_id)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "NOT_APPROVED")
    assert live.count("deployments") == 0
    assert live.outbox(APPLY_QUEUE) == []


def test_apply_queues_the_job_with_everything_the_worker_must_recheck(live: Sandbox) -> None:
    plan_id = live.approved_plan(serial=4)
    live.state.value = 4
    got = live.apply(plan_id)
    assert got.status_code == 202
    (message,) = live.outbox(APPLY_QUEUE)
    job = ApplyJob.model_validate(message)
    assert str(job.plan_id) == plan_id
    assert (job.approved_plan_hash, job.state_serial, job.action) == (HASH, 4, "apply")
    assert job.role_arn.endswith(":role/LusiformSandboxApply")  # the apply role, not the plan role
    assert job.account_id == "123456789012"
    (event,) = live.audit("apply.requested")
    assert event.after_json["plan_hash"] == HASH
    assert event.after_json["actor"] == str(live.world.a[Role.CONSULTANT].ctx.user_id)


def test_a_changed_state_serial_refuses_the_apply_and_marks_the_plan_stale(live: Sandbox) -> None:
    plan_id = live.approved_plan(serial=2)
    live.state.value = 3  # someone changed the sandbox after planning
    got = live.apply(plan_id)
    assert got.status_code == 409
    assert got.json()["detail"]["code"] == "STATE_CHANGED"
    assert live.count("deployments") == 0
    assert live.outbox(APPLY_QUEUE) == []
    plan = live.get_plan(plan_id)
    assert (plan["status"], plan["stale_serial"]) == ("stale", 3)
    (event,) = live.audit("drift.refused")
    assert event.after_json["planned_serial"] == 2
    assert event.after_json["observed_serial"] == 3
    # Nothing brings it back: not the same serial again, not a retry.
    live.state.value = 2
    again = live.apply(plan_id)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "PLAN_NOT_CURRENT")


def test_there_is_no_parameter_that_skips_the_serial_check(live: Sandbox) -> None:
    plan_id = live.approved_plan(serial=2)
    live.state.value = 9
    for extra in ({"force": True}, {"skip_serial_check": True}, {"override": True}):
        got = live.post(f"/api/sandbox/plans/{plan_id}/apply", json=extra)
        assert got.status_code in (409, 422)
    assert live.count("deployments") == 0
    for query in ("?force=true", "?override=1"):
        got = live.post(f"/api/sandbox/plans/{plan_id}/apply{query}")
        assert got.status_code == 409


def test_the_serial_is_checked_at_approval_too(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id, serial=1)
    live.state.value = 2
    got = live.approve(plan_id)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "STATE_CHANGED")
    assert live.count("plan_approvals") == 1
    assert live.get_plan(plan_id)["status"] == "stale"


def test_a_plan_runs_at_most_once(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    assert live.apply(plan_id).status_code == 202
    again = live.apply(plan_id)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "ALREADY_RUN")
    assert len(live.outbox(APPLY_QUEUE)) == 1


def test_an_apply_plan_cannot_be_destroyed_and_the_other_way_round(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    got = live.destroy(plan_id)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "WRONG_PLAN_KIND")
    assert live.count("deployments") == 0


def test_export_must_still_pass_when_the_plan_runs(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    with live.world.engine.begin() as conn:
        conn.execute(
            text("DELETE FROM diagram_artifacts WHERE partner_id = :p"),
            {"p": live.world.a.partner_id},
        )
    got = live.apply(plan_id)
    assert got.status_code == 409
    assert got.json()["detail"]["code"] == "EXPORT_BLOCKED"


def test_the_run_results_are_applied_once_and_outputs_are_kept(live: Sandbox) -> None:
    plan_id = live.run_to_live()
    deployment = live.get_plan(plan_id)["deployment"]
    assert deployment["status"] == "succeeded"
    assert deployment["outputs"] == {"alb_dns_name": "lb.example.com"}
    assert deployment["counts"]["added"] == 3
    # A replay changes nothing.
    again = ApplySucceeded(
        job_id=uuid.UUID(deployment["id"]),
        counts=ApplyCounts(added=0, changed=0, destroyed=0),
        outputs={"alb_dns_name": "other"},
    )
    assert apply_result(live.world.db, again) is Applied.DUPLICATE
    assert live.get_plan(plan_id)["deployment"]["outputs"] == {"alb_dns_name": "lb.example.com"}
    assert len(live.audit("apply.succeeded")) == 1


def test_a_worker_refusal_for_a_changed_serial_makes_the_plan_stale(live: Sandbox) -> None:
    plan_id = live.approved_plan()
    assert live.apply(plan_id).status_code == 202
    deployment = uuid.UUID(live.get_plan(plan_id)["deployment"]["id"])
    apply_result(
        live.world.db,
        ApplyFailed(job_id=deployment, code="STATE_CHANGED", message="The sandbox changed."),
    )
    plan = live.get_plan(plan_id)
    assert plan["status"] == "stale"
    assert plan["deployment"]["status"] == "failed"
    assert plan["deployment"]["error_code"] == "STATE_CHANGED"
    assert len(live.audit("drift.refused")) == 1


def test_a_result_of_the_wrong_kind_for_its_job_is_left_on_the_queue(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    # An apply result that names a plan id (not a deployment id).
    got = apply_result(live.world.db, ApplyStarted(job_id=uuid.UUID(plan_id)))
    assert got is Applied.UNKNOWN_JOB


def test_a_verify_result_is_recorded_for_the_right_role(live: Sandbox) -> None:
    account = rows(
        live.world,
        "SELECT id FROM sandbox_accounts WHERE partner_id = :p",
        p=live.world.a.partner_id,
    )[0].id
    started = live.post("/api/admin/sandbox-accounts/verify", headers=live.admin)
    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    assert {
        m["role"] for m in live.outbox(PLAN_QUEUE) + live.outbox(APPLY_QUEUE) if "role" in m
    } == {
        "plan",
        "apply",
    }
    apply_result(live.world.db, VerifyFinished(job_id=account, role="plan", ok=True))
    mid = live.client.get("/api/admin/sandbox-accounts", headers=live.admin).json()
    assert (mid["status"], mid["plan_role_status"], mid["apply_role_status"]) == (
        "pending",
        "verified",
        "pending",
    )
    apply_result(
        live.world.db,
        VerifyFinished(
            job_id=account, role="apply", ok=False, reason="The role could not be assumed."
        ),
    )
    end = live.client.get("/api/admin/sandbox-accounts", headers=live.admin).json()
    assert (end["status"], end["failure_reason"]) == ("failed", "The role could not be assumed.")


# --- teardown ----------------------------------------------------------------------------------


def test_there_is_nothing_to_tear_down_before_an_apply(live: Sandbox) -> None:
    got = live.post(live.url("sandbox/teardown-plans"))
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "NOTHING_TO_TEAR_DOWN")


def test_teardown_has_its_own_plan_approval_and_audit(live: Sandbox) -> None:
    apply_plan = live.run_to_live()
    summary = live.client.get(live.url("sandbox"), headers=live.consultant).json()
    assert summary["live"] is True

    teardown = live.post(live.url("sandbox/teardown-plans"))
    assert teardown.status_code == 202
    plan = teardown.json()
    assert (plan["action"], plan["id"] != apply_plan) == ("destroy", True)
    (job,) = [
        PlanJob.model_validate(m) for m in live.outbox(PLAN_QUEUE) if m.get("action") == "destroy"
    ]
    assert (
        job.variables["container_image"] == BODY["container_image"]
    )  # same variables as the apply

    live.plan_ready(plan["id"], plan_hash=OTHER, serial=1)
    live.state.value = 1
    # The apply plan's approval does not run a teardown.
    assert live.destroy(plan["id"]).json()["detail"]["code"] == "NOT_APPROVED"
    assert live.approve(plan["id"], plan_hash=OTHER).status_code == 201
    assert live.destroy(plan["id"]).status_code == 202
    (event,) = live.audit("destroy.requested")
    assert event.after_json["plan_hash"] == OTHER
    assert len(live.audit("destroy_plan.approved")) == 1
    (message,) = [m for m in live.outbox(APPLY_QUEUE) if m["action"] == "destroy"]
    assert message["approved_plan_hash"] == OTHER


def test_after_a_successful_teardown_nothing_is_live(live: Sandbox) -> None:
    live.run_to_live()
    plan = live.post(live.url("sandbox/teardown-plans")).json()
    live.plan_ready(plan["id"], plan_hash=OTHER, serial=1)
    live.state.value = 1
    live.approve(plan["id"], plan_hash=OTHER)
    live.destroy(plan["id"])
    deployment = uuid.UUID(live.get_plan(plan["id"])["deployment"]["id"])
    apply_result(
        live.world.db,
        ApplySucceeded(
            job_id=deployment, counts=ApplyCounts(added=0, changed=0, destroyed=3), outputs={}
        ),
    )
    assert live.client.get(live.url("sandbox"), headers=live.consultant).json()["live"] is False
    again = live.post(live.url("sandbox/teardown-plans"))
    assert again.json()["detail"]["code"] == "NOTHING_TO_TEAR_DOWN"


# --- the account and the external id -----------------------------------------------------------


def test_the_external_id_is_shown_only_in_the_setup_view_after_a_fresh_sign_in(
    live: Sandbox,
) -> None:
    account = live.world.a[Role.PARTNER_ADMIN]
    old = {"Authorization": f"Bearer {make_token(account.sub, auth_time=int(time.time()) - 3600)}"}
    stale = live.client.get("/api/admin/sandbox-accounts/setup", headers=old)
    assert stale.status_code == 401
    assert stale.json()["detail"]["code"] == "REAUTH_REQUIRED"
    assert EXTERNAL_ID not in stale.text

    fresh = live.client.get("/api/admin/sandbox-accounts/setup", headers=live.admin)
    assert fresh.status_code == 200
    assert fresh.headers["cache-control"] == "no-store"
    body = fresh.json()
    assert EXTERNAL_ID in fresh.text
    # Both roles trust only their own worker role, with the external id and a session name.
    plan_trust = body["plan_role"]["trust_policy"]["Statement"][0]
    apply_trust = body["apply_role"]["trust_policy"]["Statement"][0]
    assert plan_trust["Principal"] == {"AWS": "arn:aws:iam::111111111111:role/lusiform-plan-worker"}
    assert apply_trust["Principal"] == {
        "AWS": "arn:aws:iam::111111111111:role/lusiform-apply-worker"
    }
    assert live.audit("sandbox.setup_viewed")

    # No other response carries it.
    others = [
        live.client.get("/api/admin/sandbox-accounts", headers=live.admin),
        live.client.get(live.url("sandbox"), headers=live.consultant),
    ]
    assert all(EXTERNAL_ID not in r.text for r in others)
    assert all(EXTERNAL_ID not in str(e.after_json) for e in live.audit("sandbox.setup_viewed"))


def test_only_a_partner_admin_sees_the_setup_view_and_manages_the_account(live: Sandbox) -> None:
    for role in (Role.CONSULTANT, Role.PLATFORM_OPERATOR):
        headers = live.world.a[role].headers
        assert (
            live.client.get("/api/admin/sandbox-accounts/setup", headers=headers).status_code == 403
        )
        assert live.client.get("/api/admin/sandbox-accounts", headers=headers).status_code in (403,)
        assert (
            live.client.post("/api/admin/sandbox-accounts/verify", headers=headers).status_code
            == 403
        )


def _lonely_admin(world: World) -> dict[str, str]:
    """A partner admin of a fresh partner that has no sandbox account yet."""
    from sqlalchemy.orm import Session

    from app.data.models import Partner, User, UserRole

    with Session(world.engine) as s:
        partner = Partner(name=f"lonely-{uuid.uuid4().hex}")
        s.add(partner)
        s.flush()
        sub = f"lonely-{uuid.uuid4().hex}"
        user = User(
            partner_id=partner.id, email=f"{sub}@example.com", cognito_sub=sub, status="active"
        )
        s.add(user)
        s.flush()
        s.add(UserRole(user_id=user.id, role="partner_admin", partner_id=partner.id))
        s.commit()
    return {"Authorization": f"Bearer {make_token(sub)}"}


def test_onboarding_creates_two_roles_and_an_external_id_reference(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sb = Sandbox(world, monkeypatch)
    # Template versions in the test database are drafts: allow them as the dev setting does.
    headers = _lonely_admin(world)
    body = {"aws_account_id": "210987654321", "name": "Acme sandbox", "region": "us-east-1"}
    got = sb.client.post("/api/admin/sandbox-accounts", headers=headers, json=body)
    assert got.status_code == 201, got.text
    out = got.json()
    assert out["status"] == "pending"
    assert out["plan_role_arn"] == "arn:aws:iam::210987654321:role/LusiformSandboxPlan"
    assert out["apply_role_arn"] == "arn:aws:iam::210987654321:role/LusiformSandboxApply"
    assert "secret" not in got.text.lower() and EXTERNAL_ID not in got.text
    again = sb.client.post("/api/admin/sandbox-accounts", headers=headers, json=body)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "ALREADY_ONBOARDED")


@pytest.mark.parametrize(
    "change",
    [
        {"aws_account_id": "12345"},
        {"aws_account_id": "12345678901x"},
        {"region": "mars-north-1"},
        {"role_base": "bad/name"},
        {"name": "x"},
    ],
)
def test_onboarding_refuses_invalid_input(
    world: World, monkeypatch: pytest.MonkeyPatch, change: dict[str, str]
) -> None:
    sb = Sandbox(world, monkeypatch)
    body = {
        "aws_account_id": "210987654321",
        "name": "Acme sandbox",
        "region": "us-east-1",
        **change,
    }
    got = sb.client.post("/api/admin/sandbox-accounts", headers=_lonely_admin(world), json=body)
    assert got.status_code in (409, 422)
    assert got.status_code == 422


def test_every_sandbox_write_is_audited_with_the_actor_and_partner(live: Sandbox) -> None:
    live.run_to_live()
    plan = live.post(live.url("sandbox/teardown-plans")).json()
    live.plan_ready(plan["id"], plan_hash=OTHER, serial=1)
    live.state.value = 1
    live.approve(plan["id"], plan_hash=OTHER)
    live.destroy(plan["id"])
    found = rows(
        live.world,
        "SELECT action, actor_user_id, partner_id FROM audit_events WHERE partner_id = :p "
        "AND (action LIKE 'plan.%' OR action LIKE 'apply.%' OR action LIKE 'destroy%')",
        p=live.world.a.partner_id,
    )
    actions = {r.action for r in found}
    assert {
        "plan.requested",
        "plan.ready",
        "plan.approved",
        "apply.requested",
        "apply.started",
        "apply.succeeded",
        "destroy_plan.requested",
        "destroy_plan.approved",
        "destroy.requested",
    } <= actions
    assert {r.partner_id for r in found} == {live.world.a.partner_id}
    assert all(
        r.actor_user_id is not None for r in found if r.action.endswith(("requested", "approved"))
    )


def test_plan_files_are_served_only_to_their_own_partner(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    ok = live.client.get(f"/api/sandbox/plans/{plan_id}/text", headers=live.consultant)
    assert ok.status_code == 200
    assert ok.text == "+ aws_vpc.this"
    other = live.client.get(
        f"/api/sandbox/plans/{plan_id}/text", headers=live.world.b[Role.CONSULTANT].headers
    )
    assert other.status_code == 404


# --- the daily live-resources report -----------------------------------------------------------


def test_the_daily_report_lists_live_versions_and_changes_nothing_else(live: Sandbox) -> None:
    from app import live_report

    live.run_to_live()
    before = {
        t: live.count(t) for t in ("deployments", "deployment_plans", "plan_approvals", "outbox")
    }
    assert live_report.run(live.world.db) >= 1
    after = {t: live.count(t) for t in before}
    assert after == before  # no plan, approval, deployment or queued job (so nothing in AWS)
    report = live.client.get("/api/admin/live-resources", headers=live.admin).json()
    assert report["count"] == 1
    assert report["live"][0]["version_number"] == live.version["number"]
    assert report["live"][0]["resources"]["added"] == 3
    # Partner B sees none of it.
    other = live.client.get(
        "/api/admin/live-resources", headers=live.world.b[Role.PARTNER_ADMIN].headers
    ).json()
    assert other["live"] == []


def test_a_torn_down_version_leaves_the_report(live: Sandbox) -> None:
    from app import live_report

    live.run_to_live()
    plan = live.post(live.url("sandbox/teardown-plans")).json()
    live.plan_ready(plan["id"], plan_hash=OTHER, serial=1)
    live.state.value = 1
    live.approve(plan["id"], plan_hash=OTHER)
    live.destroy(plan["id"])
    dep = uuid.UUID(live.get_plan(plan["id"])["deployment"]["id"])
    apply_result(
        live.world.db,
        ApplySucceeded(job_id=dep, counts=ApplyCounts(added=0, changed=0, destroyed=3), outputs={}),
    )
    live_report.run(live.world.db)
    report = live.client.get("/api/admin/live-resources", headers=live.admin).json()
    assert report["live"] == []


def test_drift_lists_resources_changed_outside_lusiform_without_values(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id)
    key = next(k for k in live.s3.objects if k.endswith(f"{plan_id}/plan.json"))
    live.s3.objects[key] = json.dumps(
        {
            "resource_drift": [
                {
                    "address": "aws_security_group.app",
                    "change": {"actions": ["update"], "after": {"description": "edited by hand"}},
                }
            ]
        }
    ).encode()
    got = live.client.get(f"/api/sandbox/plans/{plan_id}/drift", headers=live.consultant)
    assert got.json() == [{"address": "aws_security_group.app", "actions": ["update"]}]
    assert "edited by hand" not in got.text


def test_the_external_id_never_reaches_the_logs(
    live: Sandbox, capsys: pytest.CaptureFixture[str]
) -> None:
    live.client.get("/api/admin/sandbox-accounts/setup", headers=live.admin)
    live.client.get("/api/admin/sandbox-accounts", headers=live.admin)
    live.request_plan()
    captured = capsys.readouterr()
    assert EXTERNAL_ID not in captured.out + captured.err


def test_opening_the_stage_marks_a_plan_stale_when_the_state_moved(live: Sandbox) -> None:
    plan_id = live.request_plan().json()["id"]
    live.plan_ready(plan_id, serial=2)
    live.state.value = 2
    still = live.client.get(live.url("sandbox"), headers=live.consultant).json()
    assert still["apply_plan"]["status"] == "ready"
    live.state.value = 3
    moved = live.client.get(live.url("sandbox"), headers=live.consultant).json()
    assert moved["apply_plan"]["status"] == "stale"
    assert moved["apply_plan"]["can_approve"] is False
    assert [e.after_json["step"] for e in live.audit("drift.refused")] == ["open"]
    # Opening again does not write a second refusal.
    live.client.get(live.url("sandbox"), headers=live.consultant)
    assert len(live.audit("drift.refused")) == 1
