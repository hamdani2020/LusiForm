"""NFR 1: draft save and project list answer within 500 ms at pilot scale.

Pilot scale here is one partner with 200 projects of 3 versions each (the list endpoint's
page ceiling), plus validation runs on every version so status derivation does real work.
The bound is the 95th percentile of repeated calls through the real app and database.
"""

import time
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.data.models import (
    GenerationJob,
    Project,
    ProjectVersion,
    TemplateVersion,
    ValidationRun,
)
from app.enums import Role
from tests.isolation.test_versions_api import COMPLETE
from tests.isolation.world import World
from tests.test_suggestions import SCHEMA

PROJECTS = 200
VERSIONS_EACH = 3
CALLS = 20
LIMIT_SECONDS = 0.5


@pytest.fixture
def pilot_partner(world: World) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    user_id = world.a[Role.CONSULTANT].ctx.user_id
    with Session(world.engine) as s:
        template = TemplateVersion(
            template_id="startup", version="98.0.0", schema_json=SCHEMA, status="published"
        )
        s.add(template)
        s.flush()
        for i in range(PROJECTS):
            project = Project(
                partner_id=world.a.partner_id,
                name=f"Pilot project {i}",
                customer_name=f"Customer {i}",
                region="us-east-1",
                created_by=user_id,
            )
            s.add(project)
            s.flush()
            ids.append(project.id)
            for n in range(1, VERSIONS_EACH + 1):
                version = ProjectVersion(
                    partner_id=world.a.partner_id,
                    project_id=project.id,
                    number=n,
                    template_version_id=template.id,
                    intake_json={"notes": "x" * 500},
                    parameters_json={"network": {"az_count": 1}, "compute": {"min_tasks": n}},
                    created_by=user_id,
                )
                s.add(version)
                s.flush()
                job = GenerationJob(
                    partner_id=world.a.partner_id,
                    project_version_id=version.id,
                    kind="validate",
                    status="succeeded",
                )
                s.add(job)
                s.flush()
                for tool in ("terraform_fmt", "terraform_validate", "tflint", "checkov"):
                    s.add(
                        ValidationRun(
                            partner_id=world.a.partner_id,
                            project_version_id=version.id,
                            validation_job_id=job.id,
                            tool=tool,
                            tool_version="1",
                            exit_code=0,
                            status="passed",
                            severity_counts_json={},
                            created_at=datetime.now(UTC),
                        )
                    )
        s.commit()
    return ids


def _p95(samples: list[float]) -> float:
    return sorted(samples)[int(len(samples) * 0.95) - 1]


def test_project_list_meets_the_target_at_pilot_scale(
    world: World, pilot_partner: list[uuid.UUID]
) -> None:
    client = world.client()
    headers = world.a[Role.CONSULTANT].headers
    samples: list[float] = []
    for _ in range(CALLS):
        start = time.perf_counter()
        r = client.get("/api/projects?limit=200", headers=headers)
        samples.append(time.perf_counter() - start)
        assert r.status_code == 200
        assert len(r.json()) >= PROJECTS
    assert _p95(samples) < LIMIT_SECONDS, f"p95 {_p95(samples):.3f}s over {CALLS} calls"


def test_intake_draft_save_meets_the_target_at_pilot_scale(
    world: World, pilot_partner: list[uuid.UUID]
) -> None:
    client = world.client()
    headers = world.a[Role.CONSULTANT].headers
    project_id = pilot_partner[0]
    samples: list[float] = []
    for i in range(CALLS):
        body = {"intake": {**COMPLETE, "expected_users": 100 + i}}
        start = time.perf_counter()
        r = client.put(f"/api/projects/{project_id}/intake", headers=headers, json=body)
        samples.append(time.perf_counter() - start)
        assert r.status_code == 200, r.json()
    assert _p95(samples) < LIMIT_SECONDS, f"p95 {_p95(samples):.3f}s over {CALLS} calls"
