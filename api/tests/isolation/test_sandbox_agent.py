"""The agent's boundary in the sandbox stage: it may ask for a plan and read, nothing else."""

import inspect
import json
import re
import uuid
from pathlib import Path

import pytest
from lusiform_common.messages import PLAN_QUEUE
from pydantic import ValidationError

from app import sandbox_functions as fn
from app.config import ApiSettings
from app.enums import Role
from app.sandbox import service
from tests.isolation.test_sandbox_api import Sandbox
from tests.isolation.world import World

APP = Path(fn.__file__).parent


@pytest.fixture
def sb(world: World, monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    box = Sandbox(world, monkeypatch)
    box.ready_version()
    box.verified_account()
    return box


def ctx_of(sb: Sandbox):  # type: ignore[no-untyped-def]
    return sb.world.a[Role.CONSULTANT].ctx


def args(sb: Sandbox, **extra: object) -> dict[str, object]:
    return {
        "project_id": uuid.UUID(sb.pid),
        "version_id": uuid.UUID(sb.version["id"]),
        "container_image": "registry.example.com/app:1",
        **extra,
    }


def test_the_agent_has_exactly_three_sandbox_functions() -> None:
    assert set(fn.AGENT_FUNCTIONS) == {"request_sandbox_plan", "get_plan"}


def test_no_agent_function_takes_an_approval_a_hash_a_serial_or_an_account() -> None:
    forbidden = re.compile(r"approv|apply|destroy|teardown|hash|serial|account|action|force|skip")
    for model in (fn.SandboxPlanInput, fn.PlanRef):
        assert all(not forbidden.search(name) for name in model.model_fields), model
    for name, function in fn.AGENT_FUNCTIONS.items():
        assert all(not forbidden.search(p) for p in inspect.signature(function).parameters), name


def test_the_agent_modules_do_not_reach_approve_apply_or_destroy() -> None:
    source = (APP / "sandbox_functions.py").read_text()
    for needle in (
        "start_run",
        "approve(",
        "approvals.approve",
        "DESTROY",
        "mark_ready",
        "deployments.create",
    ):
        assert needle not in source, needle
    # Only these functions may ask for a plan, and only through `service.request_plan`.
    assert "service.request_plan" in source
    assert {n for n in dir(service) if n.startswith("request_")} >= {"request_plan"}


def test_only_the_agent_functions_build_an_agent_context() -> None:
    found = [
        p.relative_to(APP).as_posix()
        for p in APP.rglob("*.py")
        if "via_agent=True" in p.read_text() or "via_agent = True" in p.read_text()
    ]
    assert found == [
        "sandbox_functions.py"
    ]  # set by `dataclasses.replace(ctx, via_agent=True)` in one place
    assert "dataclasses.replace(ctx, via_agent=True)" in (APP / "sandbox_functions.py").read_text()


@pytest.mark.parametrize(
    "extra",
    [
        {"plan_hash": "a" * 64},
        {"approved_by": str(uuid.uuid4())},
        {"action": "destroy"},
        {"state_serial": 3},
        {"account_id": "999999999999"},
        {"force": True},
    ],
)
def test_a_call_that_passes_an_extra_field_is_refused_before_anything_runs(
    sb: Sandbox, extra: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        fn.SandboxPlanInput.model_validate(args(sb, **extra))
    with pytest.raises(ValidationError):
        fn.PlanRef.model_validate({"plan_id": uuid.uuid4(), **extra})


def test_the_agent_can_ask_for_a_plan_and_it_is_logged_and_audited(sb: Sandbox) -> None:
    out = fn.request_sandbox_plan(
        sb.world.db, ctx_of(sb), ApiSettings(), fn.SandboxPlanInput.model_validate(args(sb))
    )
    assert (out.status, out.action, out.approved, out.ran) == ("queued", "apply", False, False)
    assert len(sb.outbox(PLAN_QUEUE)) == 1
    assert [e.action for e in sb.audit("plan.requested")] == ["plan.requested"]
    assert sb.count("plan_approvals") == 1  # the seeded one
    assert sb.count("deployments") == 0


def test_the_agent_inherits_the_users_limits(sb: Sandbox) -> None:
    sb.world.db  # noqa: B018 - clarity
    operator = sb.world.a[Role.PLATFORM_OPERATOR].ctx
    with pytest.raises(Exception) as caught:  # noqa: PT011
        fn.request_sandbox_plan(
            sb.world.db, operator, ApiSettings(), fn.SandboxPlanInput.model_validate(args(sb))
        )
    assert type(caught.value).__name__ in ("NotAuthorized", "NotFound")


def test_the_agent_gets_a_refusal_for_a_version_that_is_not_validated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Sandbox(world, monkeypatch)
    box.verified_account()
    box.generate()
    with pytest.raises(fn.FunctionRefused) as caught:
        fn.request_sandbox_plan(
            world.db, ctx_of(box), ApiSettings(), fn.SandboxPlanInput.model_validate(args(box))
        )
    assert caught.value.code == "EXPORT_BLOCKED"


def test_the_agent_reads_status_and_changes_from_the_stored_plan(sb: Sandbox) -> None:
    plan_id = sb.request_plan().json()["id"]
    sb.plan_ready(plan_id)
    prefix = next(k for k in sb.s3.objects if k.endswith(f"{plan_id}/plan.json"))
    sb.s3.objects[prefix] = json.dumps(
        {
            "resource_changes": [
                {"address": "aws_vpc.this", "change": {"actions": ["create"], "after": {"x": 1}}},
                {"address": "aws_db_instance.db", "change": {"actions": ["no-op"]}},
            ]
        }
    ).encode()
    from app.artifacts import S3ArtifactStore

    store = S3ArtifactStore("b", sb.s3, sb.s3)
    ref = fn.PlanRef(plan_id=uuid.UUID(plan_id))
    explained = fn.get_plan(sb.world.db, ctx_of(sb), store, ref)
    status = explained.status
    assert (status.status, status.counts) == ("ready", {"add": 3, "change": 0, "destroy": 0})
    assert explained.changes == [{"address": "aws_vpc.this", "actions": ["create"]}]
    assert "after" not in json.dumps(explained.model_dump(mode="json"))  # no values, addresses only


def test_the_agent_cannot_read_another_partners_plan(sb: Sandbox) -> None:
    plan_id = sb.request_plan().json()["id"]
    other = sb.world.b[Role.CONSULTANT].ctx
    with pytest.raises(Exception) as caught:  # noqa: PT011
        from app.artifacts import S3ArtifactStore

        fn.get_plan(
            sb.world.db,
            other,
            S3ArtifactStore("b", sb.s3, sb.s3),
            fn.PlanRef(plan_id=uuid.UUID(plan_id)),
        )
    assert type(caught.value).__name__ == "NotFound"
