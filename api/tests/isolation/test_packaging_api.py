"""Downloads and the Handoff summary (tasks 6.2 to 6.4)."""

import hashlib
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from lusiform_common.messages import (
    PackageStarted,
    PackageSucceeded,
    StoredObject,
    base_package_key,
)
from lusiform_common.packaging import build_zip, read_zip
from sqlalchemy.orm import Session

from app.data.models import AssumptionSet, DiagramArtifact, Estimate
from app.enums import Role
from app.results import apply_result
from tests.isolation.test_generation_jobs import count, one_version, rows
from tests.isolation.test_terraform_stage_api import Stage
from tests.isolation.test_validation_pipeline import passing, result
from tests.isolation.world import World

ASSUMPTIONS = {"requests_per_month": 1}


@pytest.fixture
def stage(world: World) -> Stage:
    return Stage(world)


def add_estimate(stage: Stage, monthly: str = "100.00", version_id: str | None = None) -> uuid.UUID:
    vid = uuid.UUID(version_id or stage.version["id"])
    with Session(stage.world.engine) as s:
        aset = AssumptionSet(
            partner_id=stage.world.a.partner_id,
            project_version_id=vid,
            values_json=ASSUMPTIONS,
            created_by=stage.world.a[Role.CONSULTANT].ctx.user_id,
        )
        s.add(aset)
        s.flush()
        estimate = Estimate(
            partner_id=stage.world.a.partner_id,
            project_version_id=vid,
            assumption_set_id=aset.id,
            price_snapshot_at=datetime(2026, 1, 1, tzinfo=UTC),
            monthly_total=Decimal(monthly),
            annual_total=Decimal(monthly) * 12,
            line_items_json={
                "region": "us-east-1",
                "items": [
                    {
                        "service": "Fargate",
                        "terraform_resource": "aws_ecs_service.app",
                        "billing_unit": "vCPU-hour",
                        "unit_price_usd": "0.04",
                        "quantity": "730",
                        "monthly_usd": monthly,
                    }
                ],
            },
        )
        s.add(estimate)
        s.commit()
        return estimate.id


def add_diagram(stage: Stage) -> uuid.UUID:
    drawio = f"{stage.prefix}diagram/architecture.drawio"
    stage.s3.objects[drawio] = b"<mxfile/>"
    with Session(stage.world.engine) as s:
        row = DiagramArtifact(
            partner_id=stage.world.a.partner_id,
            project_version_id=uuid.UUID(stage.version["id"]),
            drawio_s3_key=drawio,
            svg_s3_key=None,
            validation_status="passed",
            parity_status="passed",
        )
        s.add(row)
        s.commit()
        return row.id


def build_base(stage: Stage) -> None:
    """What the worker does: store the base package and report success for the package job."""
    job = rows(
        stage.world,
        "SELECT id FROM generation_jobs WHERE project_version_id = :v AND kind = 'package'",
        v=stage.version["id"],
    )[0].id
    key = base_package_key(stage.world.a.partner_id, uuid.UUID(stage.pid), stage.version["number"])
    body = build_zip(
        {
            "manifest.json": stage.s3.objects[f"{stage.prefix}manifest.json"],
            "terraform/main.tf": stage.files["main.tf"],
            "validation-report.json": b"{}",
        }
    )
    stage.s3.objects[key] = body
    apply_result(stage.world.db, PackageStarted(job_id=job))
    apply_result(
        stage.world.db,
        PackageSucceeded(
            job_id=job,
            package=StoredObject(key=key, sha256=hashlib.sha256(body).hexdigest()),
            size_bytes=len(body),
        ),
    )


def ready(stage: Stage) -> None:
    """Generated, validated with parity, and the base package built."""
    stage.generate()
    stage.validate()
    build_base(stage)


def download(stage: Stage, role: Role = Role.CONSULTANT, **body: Any) -> Any:
    return stage.client.post(
        stage.url("downloads"),
        headers=stage.world.a[role].headers,
        json=body or {"kind": "base"},
    )


def audit_rows(stage: Stage) -> list[Any]:
    return rows(
        stage.world,
        "SELECT action, after_json FROM audit_events "
        "WHERE partner_id = :p AND action = 'package.downloaded'",
        p=stage.world.a.partner_id,
    )


# --- blocked ---------------------------------------------------------------------------------


def test_nothing_is_downloadable_before_validation(stage: Stage) -> None:
    stage.generate()
    got = download(stage)
    assert got.status_code == 409 and "validation has not finished" in got.json()["detail"]
    assert audit_rows(stage) == [] and stage.s3.presigned == []


def test_a_passing_gate_with_pending_parity_is_refused(stage: Stage) -> None:
    stage.generate()
    stage.validate(parity=False)
    got = download(stage)
    assert got.status_code == 409
    assert "diagram parity check has not passed" in got.json()["detail"]
    assert audit_rows(stage) == [] and stage.s3.presigned == []


@pytest.mark.parametrize("tool", ["terraform_fmt", "terraform_validate", "tflint", "checkov"])
def test_a_failing_validator_refuses_the_download_for_both_kinds(stage: Stage, tool: str) -> None:
    stage.generate()
    results = [result(tool, "failed", high=1) if r.tool == tool else r for r in passing()]
    stage.validate(results)
    add_estimate(stage)
    for body in ({"kind": "base"}, {"kind": "full"}):
        got = download(stage, Role.CONSULTANT, **body)
        assert got.status_code == 409 and "Export is blocked" in got.json()["detail"], body
    assert audit_rows(stage) == [] and stage.s3.presigned == []


def test_an_errored_validator_refuses_the_download(stage: Stage) -> None:
    stage.generate()
    stage.validate([result("tflint", "errored") if r.tool == "tflint" else r for r in passing()])
    assert download(stage).status_code == 409
    assert stage.s3.presigned == []


def test_a_passing_version_without_a_base_package_yet_is_told_to_wait(stage: Stage) -> None:
    stage.generate()
    stage.validate()  # the package job is queued, not run
    got = download(stage)
    assert got.status_code == 409 and "being prepared" in got.json()["detail"]
    again = download(stage)
    assert again.status_code == 409
    assert (
        count(
            stage.world,
            "generation_jobs",
            "project_version_id = :v AND kind = 'package'",
            v=stage.version["id"],
        )
        == 1
    )


# --- who may ask -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_download(stage: Stage, role: Role) -> None:
    ready(stage)
    assert download(stage, role).status_code == 403
    assert audit_rows(stage) == []


def test_the_other_partner_gets_a_404_not_a_link(stage: Stage) -> None:
    ready(stage)
    got = stage.client.post(
        stage.url("downloads"),
        headers=stage.world.b[Role.CONSULTANT].headers,
        json={"kind": "base"},
    )
    assert got.status_code == 404
    assert stage.s3.presigned == [] and audit_rows(stage) == []


def test_an_unknown_kind_is_rejected(stage: Stage) -> None:
    ready(stage)
    assert download(stage, kind="everything").status_code == 422


# --- the base package ------------------------------------------------------------------------


def test_the_base_download_is_a_five_minute_link_with_an_id_only_name(stage: Stage) -> None:
    ready(stage)
    got = download(stage)
    assert got.status_code == 201
    body = got.json()
    key = base_package_key(stage.world.a.partner_id, uuid.UUID(stage.pid), stage.version["number"])
    assert body["expires_in_seconds"] == 300
    assert body["filename"] == f"lusiform-{stage.pid}-v{stage.version['number']}.zip"
    assert body["url"].startswith("https://s3.test/") and key in body["url"]
    assert "X-Amz-Expires=300" in body["url"]
    link = stage.s3.presigned[-1]
    assert link["Key"] == key and link["expires"] == 300
    assert link["ResponseContentDisposition"] == f'attachment; filename="{body["filename"]}"'


def test_every_issued_link_appends_an_audit_row(stage: Stage) -> None:
    ready(stage)
    download(stage)
    download(stage)
    logged = audit_rows(stage)
    assert len(logged) == 2
    assert logged[0].after_json["kind"] == "base"
    assert logged[0].after_json["expires_in_seconds"] == 300
    assert logged[0].after_json["version_number"] == stage.version["number"]
    assert len(stage.s3.presigned) == 2


def test_a_link_cannot_outlive_five_minutes() -> None:
    from app.artifacts import S3ArtifactStore
    from tests.estimate_support import FakeS3

    store = S3ArtifactStore("b", FakeS3(), FakeS3())
    owner = uuid.uuid4()
    with pytest.raises(ValueError):
        store.presign(owner, f"{owner}/x", filename="a.zip", expires_in=301)
    with pytest.raises(ValueError):
        store.presign(owner, f"{owner}/x", filename="a.zip", expires_in=0)


def test_a_link_for_another_partners_key_is_never_signed() -> None:
    from app.artifacts import S3ArtifactStore
    from app.errors import NotFound
    from tests.estimate_support import FakeS3

    s3 = FakeS3()
    store = S3ArtifactStore("b", s3, s3)
    with pytest.raises(NotFound):
        store.presign(uuid.uuid4(), f"{uuid.uuid4()}/x", filename="a.zip", expires_in=300)
    assert s3.presigned == []


# --- the full package ------------------------------------------------------------------------


def test_the_full_package_adds_the_estimate_csv_named_with_its_number(stage: Stage) -> None:
    ready(stage)
    add_estimate(stage, "100.00")
    second = add_estimate(stage, "250.00")
    got = download(stage, kind="full", estimate_id=str(second))
    assert got.status_code == 201
    body = got.json()
    assert body["estimate_number"] == 2
    assert body["filename"] == f"lusiform-{stage.pid}-v{stage.version['number']}-e2.zip"

    key = next(k for k in stage.s3.objects if "packages/full-" in k)
    entries = read_zip(stage.s3.objects[key])
    csv_name = f"estimate/estimate-v{stage.version['number']}-e2.csv"
    assert csv_name in entries
    assert b"250.00" in entries[csv_name]
    assert {"manifest.json", "terraform/main.tf", "validation-report.json"} <= set(entries)
    assert hashlib.sha256(stage.s3.objects[key]).hexdigest() == body["sha256"]
    assert stage.s3.presigned[-1]["Key"] == key


def test_the_full_package_names_the_latest_estimate_when_none_is_chosen(stage: Stage) -> None:
    ready(stage)
    add_estimate(stage, "100.00")
    add_estimate(stage, "250.00")
    assert download(stage, kind="full").json()["estimate_number"] == 2


def test_the_full_package_includes_the_diagram_files_that_exist(stage: Stage) -> None:
    ready(stage)
    add_estimate(stage)
    add_diagram(stage)
    download(stage, kind="full")
    key = next(k for k in stage.s3.objects if "packages/full-" in k)
    entries = read_zip(stage.s3.objects[key])
    assert entries["diagram/architecture.drawio"] == b"<mxfile/>"
    assert "diagram/architecture.svg" not in entries


def test_the_same_inputs_reuse_the_stored_full_package(stage: Stage) -> None:
    ready(stage)
    estimate = add_estimate(stage)
    first = download(stage, kind="full", estimate_id=str(estimate)).json()
    writes = len(stage.s3.writes)
    second = download(stage, kind="full", estimate_id=str(estimate)).json()
    assert second["sha256"] == first["sha256"]
    assert len(stage.s3.writes) == writes  # nothing was built or written again
    assert count(stage.world, "artifacts", "kind = 'package_full'") == 1
    assert len(audit_rows(stage)) == 2  # but each link is audited


def test_a_new_estimate_or_diagram_builds_a_new_package(stage: Stage) -> None:
    ready(stage)
    one = add_estimate(stage, "100.00")
    download(stage, kind="full", estimate_id=str(one))
    two = add_estimate(stage, "250.00")
    download(stage, kind="full", estimate_id=str(two))
    add_diagram(stage)
    download(stage, kind="full", estimate_id=str(two))
    keys = {k for k in stage.s3.objects if "packages/full-" in k}
    assert len(keys) == 3


def test_a_full_package_needs_an_estimate_of_this_version(stage: Stage) -> None:
    ready(stage)
    assert download(stage, kind="full").status_code == 422  # no estimate yet
    _, elsewhere = one_version(stage.world)
    foreign = add_estimate(stage, version_id=elsewhere["id"])
    assert download(stage, kind="full", estimate_id=str(foreign)).status_code == 404


def test_a_base_package_that_changed_in_storage_is_not_repackaged(stage: Stage) -> None:
    ready(stage)
    add_estimate(stage)
    key = base_package_key(stage.world.a.partner_id, uuid.UUID(stage.pid), stage.version["number"])
    stage.s3.objects[key] += b"x"
    got = download(stage, kind="full")
    assert got.status_code == 409 and "recorded hash" in got.json()["detail"]
    assert not [k for k in stage.s3.objects if "packages/full-" in k]


def test_no_user_text_reaches_a_package_name(stage: Stage) -> None:
    ready(stage)
    estimate = add_estimate(stage)
    body = download(stage, kind="full", estimate_id=str(estimate)).json()
    keys = [k for k in stage.s3.objects if "packages/" in k]
    project = rows(
        stage.world, "SELECT name, customer_name FROM projects WHERE id = :p", p=stage.pid
    )[0]
    for text in [body["filename"], body["url"], *keys]:
        assert project.name.lower() not in text.lower()
        assert project.customer_name.lower() not in text.lower()


# --- the Handoff summary ---------------------------------------------------------------------


def handoff(stage: Stage) -> dict[str, Any]:
    got = stage.get("handoff")
    assert got.status_code == 200
    body: dict[str, Any] = got.json()
    return body


def item(body: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(i for i in body["contents"] if i["id"] == name)
    return found


def test_the_summary_says_what_is_not_available_instead_of_a_placeholder(stage: Stage) -> None:
    stage.generate()
    body = handoff(stage)
    assert body["gate"]["state"] == "running" and body["parity"] == "pending"
    assert body["package_state"] == "blocked" and body["can_download"] is False
    assert body["estimate"] is None and body["sandbox"] is None
    for name in ("terraform_package", "validation_report", "estimate_csv", "diagram"):
        found = item(body, name)
        assert found["available"] is False and found["size_bytes"] is None
        assert found["unavailable_reason"]


def test_the_summary_when_everything_is_ready(stage: Stage) -> None:
    ready(stage)
    add_estimate(stage, "123.40")
    add_diagram(stage)
    body = handoff(stage)
    assert body["gate"] == {"state": "passed", "reasons": []}
    assert body["parity"] == "passed" and body["package_state"] == "ready"
    assert body["can_download"] is True
    assert body["estimate"]["monthly_total_usd"] == "123.40"
    assert body["estimate"]["number"] == 1
    package = item(body, "terraform_package")
    assert package["available"] is True and package["size_bytes"] > 0
    assert item(body, "validation_report")["available"] is True
    assert item(body, "estimate_csv")["available"] is True
    assert item(body, "diagram")["available"] is True


def test_the_summary_when_blocked_gives_the_reason(stage: Stage) -> None:
    stage.generate()
    stage.validate(
        [result("checkov", "failed", high=2) if r.tool == "checkov" else r for r in passing()]
    )
    body = handoff(stage)
    assert body["gate"]["state"] == "failed"
    assert any("checkov" in r for r in body["gate"]["reasons"])
    assert body["package_state"] == "blocked" and body["can_download"] is False


def test_a_passed_gate_with_the_package_still_building_reads_preparing(stage: Stage) -> None:
    stage.generate()
    stage.validate()
    body = handoff(stage)
    assert body["package_state"] == "preparing" and body["can_download"] is False
    assert item(body, "terraform_package")["unavailable_reason"] == "Being prepared."
