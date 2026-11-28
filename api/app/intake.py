"""The intake schema: nine fields describing a startup workload.

`Intake` is the complete model (all eight required fields present). Draft saves
validate only the fields provided: use `validate_partial`, which checks each
provided field against the same annotation `Intake` uses, so the two cannot drift.
"""

from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from app.config import get_settings


class WorkloadType(StrEnum):
    SAAS_WEB_APP_API = "saas_web_app_api"
    CUSTOMER_PORTAL_SPA_BACKEND = "customer_portal_spa_backend"
    INTERNAL_TOOL = "internal_tool"
    MOBILE_APP_BACKEND = "mobile_app_backend"


class AvailabilityTarget(StrEnum):
    P99_5 = "99.5"
    P99_9 = "99.9"


class DataSensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"


NOTES_MAX_LENGTH = 4000

# Strict numerics so JSON `true` or "5" is not silently accepted.
ExpectedUsers = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
RequestsPerDay = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
PeakMultiplier = Annotated[float, Field(strict=True, ge=1.0, le=20.0)]
BudgetCeilingUsd = Annotated[float, Field(strict=True, ge=1, le=1_000_000)]
Notes = Annotated[str, Field(max_length=NOTES_MAX_LENGTH)]


def _region_schema(schema: dict[str, Any]) -> None:
    schema["enum"] = list(get_settings().supported_regions)


Region = Annotated[str, Field(json_schema_extra=_region_schema)]


class Intake(BaseModel):
    """Complete intake. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    workload_type: WorkloadType
    region: Region
    expected_users: ExpectedUsers
    requests_per_day: RequestsPerDay
    peak_multiplier: PeakMultiplier
    availability_target: AvailabilityTarget
    data_sensitivity: DataSensitivity
    budget_ceiling_usd: BudgetCeilingUsd
    notes: Notes | None = None

    @field_validator("region")
    @classmethod
    def _region_supported(cls, value: str) -> str:
        return check_region(value)


def check_region(value: str) -> str:
    supported = get_settings().supported_regions
    if value not in supported:
        raise ValueError(f"region must be one of: {', '.join(supported)}")
    return value


REQUIRED_FIELDS: tuple[str, ...] = tuple(
    name for name, info in Intake.model_fields.items() if info.is_required()
)
FIELD_NAMES: tuple[str, ...] = tuple(Intake.model_fields)

_field_adapters: dict[str, TypeAdapter[Any]] = {
    name: TypeAdapter(info.rebuild_annotation()) for name, info in Intake.model_fields.items()
}


class IntakeValidationError(ValueError):
    """Draft validation failed. `errors` maps field name to a message naming it."""

    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors.values()))


def validate_partial(data: dict[str, Any]) -> dict[str, Any]:
    """Validate only the provided fields of a draft and return them normalized.

    Missing fields are fine. Unknown fields and invalid values raise
    `IntakeValidationError` with one message per field, each naming the field.
    `None` is invalid for every field except `notes`.
    """
    errors: dict[str, str] = {}
    out: dict[str, Any] = {}
    for name, value in data.items():
        adapter = _field_adapters.get(name)
        if adapter is None:
            errors[name] = f"{name}: unknown field"
            continue
        try:
            checked = adapter.validate_python(value)
            if name == "region":
                check_region(checked)
        except ValidationError as exc:
            errors[name] = f"{name}: {exc.errors()[0]['msg']}"
            continue
        except ValueError as exc:
            errors[name] = f"{name}: {exc}"
            continue
        out[name] = checked.value if isinstance(checked, StrEnum) else checked
    if errors:
        raise IntakeValidationError(errors)
    return out
