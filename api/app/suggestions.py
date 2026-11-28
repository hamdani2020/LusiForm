"""Parameter suggestions: turn a validated intake into template parameters.

`suggest_parameters` is pure. It does no I/O and uses no randomness, so the same
intake and template schema always give the same parameters. It applies rules in a
fixed order:

1. Start from the template schema defaults.
2. Availability: 99.9 -> `network.az_count = 2`; 99.5 -> `1`.
3. Traffic: pick `compute.min_tasks` and `compute.max_tasks` from a fixed table
   keyed on `requests_per_day * peak_multiplier`, then clamp to schema bounds.

Data sensitivity changes no parameter (encryption is always on in the template).
"""

import copy
from collections.abc import Mapping
from typing import Any

from app.intake import AvailabilityTarget, Intake

# PLACEHOLDER: these thresholds and task counts are not reviewed. They await the
# AWS reviewer (intake-and-versions design, open question 2). Change them only
# with that review; tests pin the current values.
#
# Each row is (upper bound of peak requests per day, inclusive; min_tasks; max_tasks).
# The last row has no bound and catches everything above the previous one.
TRAFFIC_TASK_TABLE: tuple[tuple[float | None, int, int], ...] = (
    (1_000_000, 2, 4),
    (10_000_000, 2, 6),
    (100_000_000, 4, 10),
    (1_000_000_000, 6, 16),
    (None, 10, 20),
)

_AZ_BY_AVAILABILITY: dict[AvailabilityTarget, int] = {
    AvailabilityTarget.P99_5: 1,
    AvailabilityTarget.P99_9: 2,
}


def schema_defaults(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Build the nested default parameter set from a template parameter schema."""
    out: dict[str, Any] = {}
    for group, group_schema in schema.get("properties", {}).items():
        out[group] = {
            name: copy.deepcopy(prop["default"])
            for name, prop in group_schema.get("properties", {}).items()
            if "default" in prop
        }
    return out


def _bounds(schema: Mapping[str, Any], group: str, name: str) -> tuple[int | None, int | None]:
    prop = schema.get("properties", {}).get(group, {}).get("properties", {}).get(name, {})
    return prop.get("minimum"), prop.get("maximum")


def _clamp(value: int, low: int | None, high: int | None) -> int:
    if low is not None:
        value = max(value, low)
    if high is not None:
        value = min(value, high)
    return value


def tasks_for_traffic(requests_per_day: int, peak_multiplier: float) -> tuple[int, int]:
    """Return (min_tasks, max_tasks) from the placeholder table, before clamping."""
    peak = requests_per_day * peak_multiplier
    for bound, min_tasks, max_tasks in TRAFFIC_TASK_TABLE:
        if bound is None or peak <= bound:
            return min_tasks, max_tasks
    raise AssertionError("TRAFFIC_TASK_TABLE must end with an unbounded row")  # pragma: no cover


def suggest_parameters(intake: Intake, template_schema: Mapping[str, Any]) -> dict[str, Any]:
    """Suggest template parameters for an intake.

    `template_schema` is the parameter JSON Schema of the template version the
    version will be cut against (its `schema.json`). Returns a new nested dict,
    for example `{"network": {"az_count": 2}, "compute": {...}, ...}`.
    """
    params = schema_defaults(template_schema)

    az_low, az_high = _bounds(template_schema, "network", "az_count")
    params.setdefault("network", {})["az_count"] = _clamp(
        _AZ_BY_AVAILABILITY[intake.availability_target], az_low, az_high
    )

    min_tasks, max_tasks = tasks_for_traffic(intake.requests_per_day, intake.peak_multiplier)
    min_low, min_high = _bounds(template_schema, "compute", "min_tasks")
    max_low, max_high = _bounds(template_schema, "compute", "max_tasks")
    min_tasks = _clamp(min_tasks, min_low, min_high)
    # Keep the cross-field rule max_tasks >= min_tasks after clamping.
    max_tasks = _clamp(max(max_tasks, min_tasks), max_low, max_high)
    compute = params.setdefault("compute", {})
    compute["min_tasks"] = min_tasks
    compute["max_tasks"] = max_tasks
    return params
