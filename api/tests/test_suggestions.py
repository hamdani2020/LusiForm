"""Tests for parameter suggestions (intake-and-versions, Requirement 3.3).

The api container does not mount `templates/`, so most tests use an inline schema
fixture shaped like the startup template's `schema.json`. One test checks the real
schema and skips when the file is not available.
"""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.intake import AvailabilityTarget, Intake
from app.suggestions import (
    TRAFFIC_TASK_TABLE,
    schema_defaults,
    suggest_parameters,
    tasks_for_traffic,
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "network": {
            "type": "object",
            "properties": {
                "az_count": {
                    "type": "integer",
                    "enum": [1, 2],
                    "minimum": 1,
                    "maximum": 2,
                    "default": 1,
                },
            },
        },
        "compute": {
            "type": "object",
            "properties": {
                "task_size": {"type": "string", "default": "0.25vcpu-0.5gb"},
                "min_tasks": {"type": "integer", "minimum": 1, "maximum": 10, "default": 2},
                "max_tasks": {"type": "integer", "minimum": 2, "maximum": 20, "default": 6},
            },
        },
    },
}


def make_intake(
    *,
    availability: AvailabilityTarget = AvailabilityTarget.P99_5,
    requests_per_day: int = 1000,
    peak_multiplier: float = 1.0,
    data_sensitivity: str = "internal",
) -> Intake:
    return Intake.model_validate(
        {
            "workload_type": "saas_web_app_api",
            "region": "us-east-1",
            "expected_users": 100,
            "requests_per_day": requests_per_day,
            "peak_multiplier": peak_multiplier,
            "availability_target": availability,
            "data_sensitivity": data_sensitivity,
            "budget_ceiling_usd": 500.0,
        }
    )


@pytest.mark.parametrize(
    ("availability", "az_count"),
    [(AvailabilityTarget.P99_9, 2), (AvailabilityTarget.P99_5, 1)],
)
def test_az_rule(availability: AvailabilityTarget, az_count: int) -> None:
    params = suggest_parameters(make_intake(availability=availability), SCHEMA)
    assert params["network"]["az_count"] == az_count


@pytest.mark.parametrize(
    ("requests_per_day", "peak_multiplier", "expected"),
    [
        (0, 1.0, (2, 4)),
        (1_000_000, 1.0, (2, 4)),  # upper bound is inclusive
        (1_000_001, 1.0, (2, 6)),
        (500_000, 2.0, (2, 4)),  # peak exactly 1,000,000
        (500_001, 2.0, (2, 6)),
        (10_000_000, 1.0, (2, 6)),
        (10_000_001, 1.0, (4, 10)),
        (100_000_000, 1.0, (4, 10)),
        (100_000_001, 1.0, (6, 16)),
        (1_000_000_000, 1.0, (6, 16)),
        (1_000_000_000, 1.5, (10, 20)),
        (1_000_000_000, 20.0, (10, 20)),
    ],
)
def test_traffic_bands_and_boundaries(
    requests_per_day: int, peak_multiplier: float, expected: tuple[int, int]
) -> None:
    intake = make_intake(requests_per_day=requests_per_day, peak_multiplier=peak_multiplier)
    params = suggest_parameters(intake, SCHEMA)
    assert (params["compute"]["min_tasks"], params["compute"]["max_tasks"]) == expected
    assert tasks_for_traffic(requests_per_day, peak_multiplier) == expected


def test_table_ends_with_unbounded_row() -> None:
    assert TRAFFIC_TASK_TABLE[-1][0] is None


def test_clamped_to_schema_bounds() -> None:
    schema = copy.deepcopy(SCHEMA)
    compute = schema["properties"]["compute"]["properties"]
    compute["min_tasks"].update(minimum=3, maximum=5)
    compute["max_tasks"].update(minimum=4, maximum=8)
    low = suggest_parameters(make_intake(requests_per_day=0), schema)["compute"]
    assert (low["min_tasks"], low["max_tasks"]) == (3, 4)
    high = suggest_parameters(
        make_intake(requests_per_day=1_000_000_000, peak_multiplier=2.0), schema
    )["compute"]
    assert (high["min_tasks"], high["max_tasks"]) == (5, 8)


def test_az_count_clamped_to_schema_bounds() -> None:
    schema = copy.deepcopy(SCHEMA)
    schema["properties"]["network"]["properties"]["az_count"]["maximum"] = 1
    params = suggest_parameters(make_intake(availability=AvailabilityTarget.P99_9), schema)
    assert params["network"]["az_count"] == 1


def test_max_tasks_never_below_min_tasks() -> None:
    schema = copy.deepcopy(SCHEMA)
    # A schema floor on min_tasks above the table's max forces max_tasks up.
    schema["properties"]["compute"]["properties"]["min_tasks"]["minimum"] = 6
    params = suggest_parameters(make_intake(requests_per_day=0), schema)
    assert params["compute"]["min_tasks"] == 6
    assert params["compute"]["max_tasks"] >= 6
    for rpd in (0, 1_000_000, 50_000_000, 500_000_000, 1_000_000_000):
        for mult in (1.0, 3.0, 20.0):
            out = suggest_parameters(
                make_intake(requests_per_day=rpd, peak_multiplier=mult), SCHEMA
            )
            assert out["compute"]["max_tasks"] >= out["compute"]["min_tasks"]


def test_other_defaults_kept_and_sensitivity_changes_nothing() -> None:
    base = suggest_parameters(make_intake(data_sensitivity="public"), SCHEMA)
    assert base["compute"]["task_size"] == "0.25vcpu-0.5gb"
    for level in ("internal", "confidential"):
        assert suggest_parameters(make_intake(data_sensitivity=level), SCHEMA) == base


def test_repeat_calls_identical_and_inputs_unmodified() -> None:
    intake = make_intake(
        availability=AvailabilityTarget.P99_9, requests_per_day=42_000_000, peak_multiplier=3.5
    )
    schema_before = copy.deepcopy(SCHEMA)
    first = suggest_parameters(intake, SCHEMA)
    second = suggest_parameters(intake, SCHEMA)
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first is not second
    assert schema_before == SCHEMA
    # Mutating a result must not leak into the schema defaults or later calls.
    first["compute"]["task_size"] = "changed"
    assert suggest_parameters(intake, SCHEMA) == second
    assert schema_defaults(SCHEMA)["compute"]["task_size"] == "0.25vcpu-0.5gb"


def _find_real_schema() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "templates" / "startup" / "1.0.0" / "schema.json"
        if candidate.is_file():
            return candidate
    app_candidate = Path("/app/templates/startup/1.0.0/schema.json")
    return app_candidate if app_candidate.is_file() else None


def test_against_real_startup_schema_when_available() -> None:
    path = _find_real_schema()
    if path is None:
        pytest.skip("templates/ is not mounted in this container")
    schema = json.loads(path.read_text())
    for availability in AvailabilityTarget:
        for rpd in (0, 5_000_000, 1_000_000_000):
            params = suggest_parameters(
                make_intake(availability=availability, requests_per_day=rpd, peak_multiplier=2.0),
                schema,
            )
            assert params["network"]["az_count"] in (1, 2)
            assert 1 <= params["compute"]["min_tasks"] <= params["compute"]["max_tasks"] <= 20
