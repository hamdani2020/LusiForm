"""The diagram in the pipeline and its API (diagram tasks 6.1, 6.3, 6.4, 7.1 to 7.3)."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from lusiform_common.messages import (
    DiagramFailed,
    DiagramJob,
    DiagramStarted,
    DiagramSucceeded,
    Mismatch,
    PackageJob,
    StoredObject,
    diagram_keys,
)
from pydantic import ValidationError

from app import diagram_service, pipeline
from app.enums import Role
from app.errors import NotAuthorized, NotFound
from app.results import UNEXPECTED_DIAGRAM, Applied, apply_result
from tests.isolation.test_generation_jobs import SHA, count, job_of, one_version, rows
from tests.isolation.test_packaging_api import audit_rows, build_base  # noqa: F401
from tests.isolation.test_terraform_stage_api import Stage
from tests.isolation.test_validation_pipeline import pass_parity, passing  # noqa: F401
from tests.isolation.world import World

DRAWIO = b"<mxfile compressed='false'/>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><g data-node-id="a" data-layer="edge"/></svg>'


@pytest.fixture
def stage(world: World) -> Stage:
    return Stage(world)


def diagram_job(stage: Stage) -> uuid.UUID:
    found = rows(
        stage.world,
        "SELECT id FROM generation_jobs WHERE project_version_id = :v AND kind = 'diagram' "
        "ORDER BY created_at DESC",
        v=stage.version["id"],
    )
    job_id: uuid.UUID = found[0].id
    return job_id


def keys(stage: Stage) -> tuple[str, str]:
    return diagram_keys(stage.world.a.partner_id, uuid.UUID(stage.pid), stage.version["number"])


def finish_diagram(
    stage: Stage,
    *,
    validation: str = "passed",
    parity: str = "passed",
    mismatches: list[Mismatch] | None = None,
    problems: list[str] | None = None,
    job: uuid.UUID | None = None,
    svg: bytes = SVG,
) -> DiagramSucceeded:
    drawio_key, svg_key = keys(stage)
    stage.s3.objects[drawio_key] = DRAWIO
    stage.s3.objects[svg_key] = svg
    message = DiagramSucceeded(
        job_id=job or diagram_job(stage),
        drawio=StoredObject(key=drawio_key, sha256=hashlib.sha256(DRAWIO).hexdigest()),
        svg=StoredObject(key=svg_key, sha256=hashlib.sha256(svg).hexdigest()),
        validation=validation,  # type: ignore[arg-type]
        parity=parity,  # type: ignore[arg-type]
        validation_problems=problems or [],
        mismatches=mismatches or [],
        node_count=12,
    )
    apply_result(stage.world.db, message)
    return message


MISSING = Mismatch(
    type="missing_in_diagram",
    subject="module.compute.aws_lb.this",
    where="terraform (module compute)",
)


def diagram_state(stage: Stage) -> dict[str, Any]:
    got = stage.get("diagram")
    assert got.status_code == 200, got.text
    body: dict[str, Any] = got.json()
    return body


def package_jobs(stage: Stage) -> int:
    return count(
        stage.world,
        "generation_jobs",
        "project_version_id = :v AND kind = 'package'",
        v=stage.version["id"],
    )


# --- 6.1 enqueue and request -----------------------------------------------------------------


def test_a_successful_generation_queues_one_diagram_job_through_the_outbox(stage: Stage) -> None:
    stage.generate()
    queued = [
        r.payload_json
        for r in rows(stage.world, "SELECT payload_json FROM outbox WHERE queue = 'jobs'")
        if r.payload_json["type"] == "diagram"
    ]
    assert len(queued) == 1
    message = DiagramJob.model_validate(queued[0])
    assert message.job_id == diagram_job(stage)
    assert message.version_id == uuid.UUID(stage.version["id"])
    assert message.manifest_sha256 == stage.manifest_sha
    assert message.graph_sha256 == SHA
    assert "diagram.requested" in [
        r.action
        for r in rows(
            stage.world,
            "SELECT action FROM audit_events WHERE partner_id = :p",
            p=stage.world.a.partner_id,
        )
    ]


def test_the_diagram_message_cannot_carry_xml_or_layout(stage: Stage) -> None:
    stage.generate()
    payload = next(
        r.payload_json
        for r in rows(stage.world, "SELECT payload_json FROM outbox WHERE queue = 'jobs'")
        if r.payload_json["type"] == "diagram"
    )
    assert not set(payload) & {"xml", "drawio", "svg", "layout", "positions", "nodes", "edges"}
    with pytest.raises(ValidationError):
        DiagramJob.model_validate({**payload, "xml": "<mxfile/>"})


def test_a_repeated_generation_result_queues_no_second_diagram_job(stage: Stage) -> None:
    stage.generate()
    stage.generate()
    assert (
        count(
            stage.world,
            "generation_jobs",
            "kind = 'diagram'",
        )
        >= 1
    )
    assert (
        count(
            stage.world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'diagram'",
            v=stage.version["id"],
        )
        == 1
    )


def test_requesting_a_diagram_returns_the_live_job_and_starts_no_duplicate(stage: Stage) -> None:
    stage.generate()
    first = stage.client.post(stage.url("diagram"), headers=stage.headers)
    second = stage.client.post(stage.url("diagram"), headers=stage.headers)
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"] == str(diagram_job(stage))
    assert first.json()["status"] == "queued"
    finish_diagram(stage)
    third = stage.client.post(stage.url("diagram"), headers=stage.headers)
    assert third.json()["id"] == first.json()["id"] and third.json()["status"] == "succeeded"
    assert (
        count(
            stage.world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'diagram'",
            v=stage.version["id"],
        )
        == 1
    )


def test_only_a_failed_diagram_job_is_replaced(stage: Stage) -> None:
    stage.generate()
    job = diagram_job(stage)
    apply_result(
        stage.world.db, DiagramFailed(job_id=job, code="render_failed", message="It failed.")
    )
    again = stage.client.post(stage.url("diagram"), headers=stage.headers)
    assert again.json()["id"] != str(job) and again.json()["status"] == "queued"


def test_a_diagram_whose_parity_failed_is_rendered_again_on_request(stage: Stage) -> None:
    stage.generate()
    first = diagram_job(stage)
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    again = stage.client.post(stage.url("diagram"), headers=stage.headers).json()
    assert again["id"] != str(first) and again["status"] == "queued"
    # While the new job is live, asking again returns it.
    assert (
        stage.client.post(stage.url("diagram"), headers=stage.headers).json()["id"] == again["id"]
    )
    state = diagram_state(stage)
    assert state["state"] == "queued" and state["downloads_allowed"] is False
    assert state["preview_available"] is False  # the old result is not the current one


def test_requesting_a_diagram_needs_the_stored_graph_and_a_consultant(stage: Stage) -> None:
    assert stage.client.post(stage.url("diagram"), headers=stage.headers).status_code == 409
    stage.generate()
    admin = stage.world.a[Role.PARTNER_ADMIN].headers
    assert stage.client.post(stage.url("diagram"), headers=admin).status_code == 403


def test_the_diagram_request_takes_no_body_that_could_carry_xml(stage: Stage) -> None:
    stage.generate()
    got = stage.client.post(stage.url("diagram"), headers=stage.headers, json={"xml": "<mxfile/>"})
    assert got.status_code == 202
    assert count(stage.world, "outbox", "payload_json::text LIKE '%mxfile%'") == 0


# --- 6.3 results -----------------------------------------------------------------------------


def test_started_marks_the_job_running_once(stage: Stage) -> None:
    stage.generate()
    job = diagram_job(stage)
    assert apply_result(stage.world.db, DiagramStarted(job_id=job)) is Applied.APPLIED
    assert apply_result(stage.world.db, DiagramStarted(job_id=job)) is Applied.DUPLICATE
    assert diagram_state(stage)["state"] == "running"


def test_a_finished_diagram_is_stored_with_its_checks_and_audited(stage: Stage) -> None:
    stage.generate()
    done = finish_diagram(stage)
    row = rows(
        stage.world,
        "SELECT validation_status, parity_status, drawio_s3_key, drawio_sha256, svg_sha256, "
        "diagram_job_id FROM diagram_artifacts WHERE project_version_id = :v",
        v=stage.version["id"],
    )
    assert len(row) == 1
    assert (row[0].validation_status, row[0].parity_status) == ("passed", "passed")
    assert row[0].drawio_s3_key == done.drawio.key and row[0].drawio_sha256 == done.drawio.sha256
    assert row[0].diagram_job_id == diagram_job(stage)
    assert "diagram.finished" in [
        r.action
        for r in rows(
            stage.world,
            "SELECT action FROM audit_events WHERE partner_id = :p",
            p=stage.world.a.partner_id,
        )
    ]


def test_a_repeated_result_writes_nothing_more(stage: Stage) -> None:
    stage.generate()
    done = finish_diagram(stage)
    assert apply_result(stage.world.db, done) is Applied.DUPLICATE
    assert (
        count(stage.world, "diagram_artifacts", "project_version_id = :v", v=stage.version["id"])
        == 1
    )


def test_a_result_naming_objects_outside_the_version_fails_the_job(stage: Stage) -> None:
    stage.generate()
    job = diagram_job(stage)
    bad = DiagramSucceeded(
        job_id=job,
        drawio=StoredObject(key=f"{stage.world.a.partner_id}/elsewhere/x.drawio", sha256=SHA),
        svg=StoredObject(key=keys(stage)[1], sha256=SHA),
        validation="passed",
        parity="passed",
        validation_problems=[],
        mismatches=[],
        node_count=1,
    )
    assert apply_result(stage.world.db, bad) is Applied.APPLIED
    got = rows(stage.world, "SELECT status, error FROM generation_jobs WHERE id = :j", j=job)[0]
    assert (got.status, got.error) == ("failed", UNEXPECTED_DIAGRAM)
    assert (
        count(stage.world, "diagram_artifacts", "project_version_id = :v", v=stage.version["id"])
        == 0
    )


def test_a_failed_diagram_job_reports_its_message(stage: Stage) -> None:
    stage.generate()
    apply_result(
        stage.world.db,
        DiagramFailed(
            job_id=diagram_job(stage), code="graph_mismatch", message="The graph changed."
        ),
    )
    state = diagram_state(stage)
    assert state["state"] == "failed" and state["error"] == "The graph changed."
    assert state["downloads_allowed"] is False and state["preview_available"] is False


# --- 6.4: the order of the two results -------------------------------------------------------


def test_validation_first_then_the_diagram_queues_exactly_one_package(stage: Stage) -> None:
    stage.generate()
    stage.validate(parity=False)
    assert package_jobs(stage) == 0
    finish_diagram(stage)
    assert package_jobs(stage) == 1


def test_the_diagram_first_then_validation_queues_exactly_one_package(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage)
    assert package_jobs(stage) == 0
    stage.validate(parity=False)
    assert package_jobs(stage) == 1


def test_a_failed_parity_blocks_packaging_in_either_order(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    stage.validate(parity=False)
    assert package_jobs(stage) == 0
    state = diagram_state(stage)
    assert state["parity"] == "failed" and state["downloads_allowed"] is False


def test_a_failed_diagram_validation_blocks_packaging(stage: Stage) -> None:
    stage.generate()
    stage.validate(parity=False)
    finish_diagram(stage, validation="failed", problems=["Cell x has no valid parent."])
    assert package_jobs(stage) == 0


def test_repeating_either_result_does_not_queue_a_second_package(stage: Stage) -> None:
    stage.generate()
    done = finish_diagram(stage)
    stage.validate(parity=False)
    apply_result(stage.world.db, done)
    assert package_jobs(stage) == 1
    with stage.world.db.system_tenant(stage.world.a.partner_id) as repos:
        version = repos.project_versions.get(uuid.UUID(stage.version["id"]))
        assert pipeline.maybe_enqueue_package(repos, version) is False
    queued = [
        r
        for r in rows(stage.world, "SELECT payload_json FROM outbox WHERE queue = 'jobs'")
        if r.payload_json["type"] == "package"
    ]
    assert len(queued) == 1
    assert PackageJob.model_validate(queued[0].payload_json).version_id == uuid.UUID(
        stage.version["id"]
    )


def test_the_version_is_validated_only_when_parity_and_the_gate_both_pass(stage: Stage) -> None:
    from tests.isolation.test_status_derivation import _status

    stage.generate()
    stage.validate(parity=False)
    assert _status(stage.world, stage.pid, stage.version["id"]) == "draft"
    finish_diagram(stage)
    assert _status(stage.world, stage.pid, stage.version["id"]) == "validated"


def test_the_newest_diagram_result_decides_parity(stage: Stage) -> None:
    from sqlalchemy.orm import Session

    from app.data.models import DiagramArtifact

    stage.generate()
    stage.validate(parity=False)
    # An older result that passed both checks...
    with Session(stage.world.engine) as s:
        s.add(
            DiagramArtifact(
                partner_id=stage.world.a.partner_id,
                project_version_id=uuid.UUID(stage.version["id"]),
                validation_status="passed",
                parity_status="passed",
                created_at=datetime(2020, 1, 1, tzinfo=UTC),
            )
        )
        s.commit()
    assert pipeline_parity(stage) is True
    # ...does not count once a newer result failed parity.
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    assert pipeline_parity(stage) is False
    assert stage.get("diagram").json()["downloads_allowed"] is False


def pipeline_parity(stage: Stage) -> bool:
    with stage.world.db.system_tenant(stage.world.a.partner_id) as repos:
        return pipeline.parity_passed(repos, uuid.UUID(stage.version["id"]))


# --- 7.1 the API -----------------------------------------------------------------------------


def test_the_state_lists_each_mismatch_with_its_type_subject_and_place(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    state = diagram_state(stage)
    assert state["state"] == "ready" and state["parity"] == "failed"
    assert state["validation"] == "passed"
    assert state["mismatches"] == [MISSING.model_dump()]
    assert state["downloads_allowed"] is False and state["preview_available"] is True


def test_a_queued_diagram_reads_pending(stage: Stage) -> None:
    stage.generate()
    state = diagram_state(stage)
    assert (state["state"], state["validation"], state["parity"]) == (
        "queued",
        "pending",
        "pending",
    )
    assert state["downloads_allowed"] is False and state["preview_available"] is False


def test_a_version_with_no_diagram_job_reads_none(stage: Stage) -> None:
    assert diagram_state(stage)["state"] == "none"


def test_the_preview_is_served_inline_with_a_locked_down_policy(stage: Stage) -> None:
    stage.generate()
    assert stage.get("diagram/preview.svg").status_code == 404
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    got = stage.get("diagram/preview.svg")
    assert got.status_code == 200 and got.content == SVG
    assert got.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in got.headers["content-security-policy"]
    assert "sandbox" in got.headers["content-security-policy"]
    assert got.headers["x-content-type-options"] == "nosniff"


def test_a_preview_that_changed_in_storage_is_not_served(stage: Stage) -> None:
    stage.generate()
    done = finish_diagram(stage)
    stage.s3.objects[done.svg.key] += b"<!-- x -->"
    assert stage.get("diagram/preview.svg").status_code == 409


@pytest.mark.parametrize("fmt", ["drawio", "svg"])
def test_a_download_is_refused_until_validation_and_parity_pass(stage: Stage, fmt: str) -> None:
    stage.generate()
    assert stage.get(f"diagram.{fmt}").status_code == 409
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    assert stage.get(f"diagram.{fmt}").status_code == 409
    assert stage.s3.presigned == []


def test_a_diagram_that_failed_validation_is_not_downloadable(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage, validation="failed", problems=["bad"])
    assert stage.get("diagram.drawio").status_code == 409


@pytest.mark.parametrize(("fmt", "key_index"), [("drawio", 0), ("svg", 1)])
def test_a_passing_diagram_downloads_through_a_five_minute_link_and_is_audited(
    stage: Stage, fmt: str, key_index: int
) -> None:
    stage.generate()
    finish_diagram(stage)
    got = stage.get(f"diagram.{fmt}")
    assert got.status_code == 200
    body = got.json()
    assert body["expires_in_seconds"] == 300
    assert body["filename"] == f"architecture-v{stage.version['number']}.{fmt}"
    link = stage.s3.presigned[-1]
    assert link["Key"] == keys(stage)[key_index] and link["expires"] == 300
    assert [r.after_json["format"] for r in audit_actions(stage, "diagram.downloaded")] == [fmt]


def audit_actions(stage: Stage, action: str) -> list[Any]:
    return rows(
        stage.world,
        "SELECT after_json FROM audit_events WHERE partner_id = :p AND action = :a",
        p=stage.world.a.partner_id,
        a=action,
    )


def test_only_consultants_download_a_diagram(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage)
    admin = stage.world.a[Role.PARTNER_ADMIN].headers
    assert stage.client.get(stage.url("diagram.drawio"), headers=admin).status_code == 403
    assert stage.s3.presigned == [] and audit_actions(stage, "diagram.downloaded") == []


def test_every_role_can_read_the_state_and_preview(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage)
    for role in Role:
        headers = stage.world.a[role].headers
        assert stage.client.get(stage.url("diagram"), headers=headers).status_code == 200
        assert (
            stage.client.get(stage.url("diagram/preview.svg"), headers=headers).status_code == 200
        )


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "tail", ["diagram", "diagram/preview.svg", "diagram.drawio", "diagram.svg"]
)
def test_a_diagram_cannot_be_edited_or_replaced(stage: Stage, method: str, tail: str) -> None:
    stage.generate()
    finish_diagram(stage)
    got = stage.client.request(method, stage.url(tail), headers=stage.headers, json={"xml": "<x/>"})
    assert got.status_code == 405


def test_the_drawio_and_svg_ride_in_the_full_package(stage: Stage) -> None:
    from tests.isolation.test_packaging_api import add_estimate

    stage.generate()
    stage.validate(parity=False)
    finish_diagram(stage)
    build_base(stage)
    add_estimate(stage)
    got = stage.client.post(stage.url("downloads"), headers=stage.headers, json={"kind": "full"})
    assert got.status_code == 201
    from lusiform_common.packaging import read_zip

    key = next(k for k in stage.s3.objects if "packages/full-" in k)
    entries = read_zip(stage.s3.objects[key])
    assert entries["diagram/architecture.drawio"] == DRAWIO
    assert entries["diagram/architecture.svg"] == SVG


# --- 7.2 the agent's functions ---------------------------------------------------------------


def ref(stage: Stage, **extra: Any) -> Any:
    return diagram_service.DiagramRef(
        project_id=uuid.UUID(stage.pid), version_id=uuid.UUID(stage.version["id"]), **extra
    )


def test_the_function_inputs_refuse_xml_and_layout(stage: Stage) -> None:
    for field in ("xml", "drawio", "layout", "positions", "svg"):
        with pytest.raises(ValidationError):
            ref(stage, **{field: "<mxfile/>"})


def test_render_drawio_returns_the_same_job_as_the_endpoint(stage: Stage) -> None:
    stage.generate()
    ctx = stage.world.a[Role.CONSULTANT].ctx
    job = diagram_service.render_drawio(stage.world.db, ctx, ref(stage))
    assert (
        str(job.id) == stage.client.post(stage.url("diagram"), headers=stage.headers).json()["id"]
    )
    assert diagram_service.render_drawio(stage.world.db, ctx, ref(stage)).id == job.id


def test_render_drawio_needs_a_consultant_and_a_graph(stage: Stage) -> None:
    ctx = stage.world.a[Role.CONSULTANT].ctx
    with pytest.raises(diagram_service.DiagramNotReady):
        diagram_service.render_drawio(stage.world.db, ctx, ref(stage))
    stage.generate()
    with pytest.raises(NotAuthorized):
        diagram_service.render_drawio(
            stage.world.db, stage.world.a[Role.PARTNER_ADMIN].ctx, ref(stage)
        )


def test_get_diagram_validation_matches_the_endpoint(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage, parity="failed", mismatches=[MISSING])
    ctx = stage.world.a[Role.CONSULTANT].ctx
    result = diagram_service.get_diagram_validation(stage.world.db, ctx, ref(stage))
    assert result.model_dump(mode="json") == diagram_state(stage)


def test_build_architecture_model_returns_the_stored_graph(stage: Stage) -> None:
    stage.generate()
    graph = {"schema": "lusiform.graph/1", "nodes": [], "edges": []}
    stage.s3.objects[f"{stage.prefix}graph.json"] = json.dumps(graph).encode()
    from app.artifacts import S3ArtifactStore

    store = S3ArtifactStore("b", stage.s3, stage.s3)
    got = diagram_service.build_architecture_model(
        stage.world.db, stage.world.a[Role.CONSULTANT].ctx, store, ref(stage)
    )
    assert got == graph


def test_the_functions_refuse_another_partners_version(stage: Stage) -> None:
    stage.generate()
    finish_diagram(stage)
    other = stage.world.b[Role.CONSULTANT].ctx
    from app.artifacts import S3ArtifactStore

    store = S3ArtifactStore("b", stage.s3, stage.s3)
    with pytest.raises(NotFound):
        diagram_service.build_architecture_model(stage.world.db, other, store, ref(stage))
    with pytest.raises(NotFound):
        diagram_service.render_drawio(stage.world.db, other, ref(stage))
    with pytest.raises(NotFound):
        diagram_service.get_diagram_validation(stage.world.db, other, ref(stage))


def test_each_call_is_logged_with_project_user_and_parameters(
    stage: Stage, capsys: pytest.CaptureFixture[str]
) -> None:
    stage.generate()
    ctx = stage.world.a[Role.CONSULTANT].ctx
    capsys.readouterr()
    diagram_service.get_diagram_validation(stage.world.db, ctx, ref(stage))
    lines = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    entry = next(e for e in lines if e.get("function") == "get_diagram_validation")
    assert entry["project_id"] == stage.pid and entry["user_id"] == str(ctx.user_id)
    assert entry["parameters"] == {"project_id": stage.pid, "version_id": stage.version["id"]}


def test_job_of_still_finds_the_generation_job(stage: Stage) -> None:
    stage.generate()
    assert job_of(stage.world, stage.version["id"]).status == "succeeded"
    _, other = one_version(stage.world)
    assert other["id"] != stage.version["id"]
