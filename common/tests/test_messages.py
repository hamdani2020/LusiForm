"""The queue message contracts."""

import json
import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from lusiform_common.messages import (
    Display,
    GenerateJob,
    GenerationFailed,
    GenerationStarted,
    GenerationSucceeded,
    StoredObject,
    artifact_prefix,
    parse_result,
)

SHA = "a" * 64


def job(**overrides: Any) -> GenerateJob:
    values: dict[str, Any] = {
        "job_id": uuid.uuid4(),
        "partner_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "version_id": uuid.uuid4(),
        "version_number": 3,
        "template": "startup",
        "template_version": "1.0.0",
        "region": "us-east-1",
        "parameters": {"network": {"az_count": 2}},
        "display": Display(project_name="Checkout", customer_name="Acme"),
    }
    values.update(overrides)
    return GenerateJob(**values)


def test_a_job_round_trips_through_json() -> None:
    original = job()
    assert GenerateJob.model_validate_json(original.model_dump_json()) == original
    assert json.loads(original.model_dump_json())["type"] == "generate"


def test_a_job_cannot_carry_notes_or_anything_unnamed() -> None:
    body = json.loads(job().model_dump_json())
    for extra in ("notes", "intake", "secret", "password"):
        with pytest.raises(ValidationError):
            GenerateJob.model_validate({**body, extra: "x"})
    with pytest.raises(ValidationError):
        GenerateJob.model_validate({**body, "display": {**body["display"], "notes": "x"}})


@pytest.mark.parametrize(
    "overrides",
    [
        {"template": "../etc"},
        {"template": "Startup"},
        {"template_version": "1.0"},
        {"template_version": "1.0.0/../x"},
        {"region": "us east 1"},
        {"region": "../x"},
        {"version_number": 0},
    ],
)
def test_values_that_could_build_a_path_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        job(**overrides)


def test_results_parse_by_type() -> None:
    job_id = uuid.uuid4()
    started = GenerationStarted(job_id=job_id)
    assert parse_result(started.model_dump_json()) == started
    ok = GenerationSucceeded(
        job_id=job_id,
        graph=StoredObject(key="p/graph.json", sha256=SHA),
        manifest=StoredObject(key="p/manifest.json", sha256=SHA),
        terraform=StoredObject(key="p/terraform/", sha256=SHA),
        file_count=27,
    )
    assert parse_result(ok.model_dump_json()) == ok
    failed = GenerationFailed(job_id=job_id, code="invalid_parameters", message="Bad input")
    assert parse_result(failed.model_dump_json()) == failed


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "{}",
        '{"type": "generation.unknown", "job_id": "' + str(uuid.uuid4()) + '"}',
        '{"type": "generation.started", "job_id": "nope"}',
        '{"type": "generation.started", "job_id": "' + str(uuid.uuid4()) + '", "x": 1}',
        '{"type": "generation.failed", "job_id": "' + str(uuid.uuid4()) + '", "code": "A b",'
        ' "message": "m"}',
    ],
)
def test_invalid_results_are_rejected(body: str) -> None:
    with pytest.raises(ValidationError):
        parse_result(body)


def test_artifact_prefix_starts_with_the_partner() -> None:
    partner, project = uuid.uuid4(), uuid.uuid4()
    assert artifact_prefix(partner, project, 4) == f"{partner}/{project}/v4/"
