from typing import Any

import pytest
from pydantic import ValidationError

from app.config import DEFAULT_SUPPORTED_REGIONS, get_settings
from app.intake import (
    FIELD_NAMES,
    REQUIRED_FIELDS,
    Intake,
    IntakeValidationError,
    validate_partial,
)


def valid() -> dict[str, Any]:
    return {
        "workload_type": "saas_web_app_api",
        "region": "us-east-1",
        "expected_users": 1000,
        "requests_per_day": 50000,
        "peak_multiplier": 3.0,
        "availability_target": "99.9",
        "data_sensitivity": "internal",
        "budget_ceiling_usd": 500,
    }


def test_nine_fields_eight_required() -> None:
    assert set(FIELD_NAMES) == {*valid(), "notes"}
    assert len(FIELD_NAMES) == 9
    assert len(REQUIRED_FIELDS) == 8
    assert "notes" not in REQUIRED_FIELDS


def test_valid_intake_and_default_regions() -> None:
    assert Intake.model_validate(valid()).notes is None
    assert get_settings().supported_regions == DEFAULT_SUPPORTED_REGIONS


def test_missing_required_field_rejected() -> None:
    data = valid()
    del data["region"]
    with pytest.raises(ValidationError):
        Intake.model_validate(data)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("workload_type", "batch"),
        ("region", "ap-south-1"),
        ("expected_users", 0),
        ("expected_users", 1_000_001),
        ("requests_per_day", -1),
        ("requests_per_day", 1_000_000_001),
        ("peak_multiplier", 0.9),
        ("peak_multiplier", 20.1),
        ("availability_target", "99.99"),
        ("data_sensitivity", "secret"),
        ("budget_ceiling_usd", 0),
        ("budget_ceiling_usd", 1_000_001),
        ("notes", "x" * 4001),
        ("expected_users", True),
    ],
)
def test_bounds_and_enums(field: str, bad: object) -> None:
    with pytest.raises(ValidationError):
        Intake.model_validate({**valid(), field: bad})
    with pytest.raises(IntakeValidationError) as err:
        validate_partial({field: bad})
    assert list(err.value.errors) == [field]
    assert err.value.errors[field].startswith(f"{field}:")


@pytest.mark.parametrize(
    ("field", "ok"),
    [
        ("expected_users", 1),
        ("expected_users", 1_000_000),
        ("requests_per_day", 0),
        ("peak_multiplier", 1.0),
        ("peak_multiplier", 20),
        ("budget_ceiling_usd", 1),
        ("notes", "x" * 4000),
    ],
)
def test_boundaries_accepted(field: str, ok: object) -> None:
    Intake.model_validate({**valid(), field: ok})


@pytest.mark.parametrize("name", ["failover_region", "compliance_baseline", "cost_guardrail"])
def test_removed_fields_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        Intake.model_validate({**valid(), name: "x"})
    with pytest.raises(IntakeValidationError):
        validate_partial({name: "x"})


def test_partial_validates_only_provided_fields() -> None:
    assert validate_partial({}) == {}
    assert validate_partial({"availability_target": "99.5", "notes": None}) == {
        "availability_target": "99.5",
        "notes": None,
    }
    with pytest.raises(IntakeValidationError) as err:
        validate_partial({"expected_users": 0, "region": "mars-1", "peak_multiplier": 2})
    assert set(err.value.errors) == {"expected_users", "region"}


def test_none_invalid_for_required_field_in_partial() -> None:
    with pytest.raises(IntakeValidationError):
        validate_partial({"region": None})


def test_region_list_is_one_config_value(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("SUPPORTED_REGIONS", '["eu-west-1"]')
    try:
        with pytest.raises(IntakeValidationError):
            validate_partial({"region": "us-east-1"})
        assert validate_partial({"region": "eu-west-1"}) == {"region": "eu-west-1"}
        assert Intake.model_json_schema()["properties"]["region"]["enum"] == ["eu-west-1"]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_notes_limit_is_4000_and_errors_and_logs_do_not_echo_notes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lusiform_common import configure_logging, get_logger

    from app.intake import NOTES_MAX_LENGTH, IntakeValidationError, validate_partial

    assert NOTES_MAX_LENGTH == 4000
    assert validate_partial({"notes": "x" * 4000}) == {"notes": "x" * 4000}
    secret = "SECRET-NOTE-" + "y" * 4000
    configure_logging("api", "INFO")
    with pytest.raises(IntakeValidationError) as info:
        validate_partial({"notes": secret})
    assert secret not in str(info.value)
    with pytest.raises(ValidationError) as full:
        Intake(**{**valid(), "notes": secret})
    log = get_logger()
    log.error("bad_intake", exc_info=full.value, errors=info.value.errors, intake={"notes": secret})
    log.error("bad_draft", exc_info=info.value, intake={"notes": secret})
    assert "SECRET-NOTE" not in capsys.readouterr().out


_BAD_VALUES: dict[str, object] = {
    "workload_type": "batch",
    "region": "ap-south-1",
    "expected_users": 0,
    "requests_per_day": -1,
    "peak_multiplier": 0.9,
    "availability_target": "99.99",
    "data_sensitivity": "secret",
    "budget_ceiling_usd": 0,
    "notes": "x" * 4001,
}


@pytest.mark.parametrize("field", list(_BAD_VALUES))
def test_every_field_error_names_the_field_in_both_paths(field: str) -> None:
    with pytest.raises(ValidationError) as full:
        Intake.model_validate({**valid(), field: _BAD_VALUES[field]})
    assert [e["loc"][0] for e in full.value.errors()] == [field]
    with pytest.raises(IntakeValidationError) as part:
        validate_partial({field: _BAD_VALUES[field]})
    assert part.value.errors[field].startswith(f"{field}: ")
    assert field in str(part.value)


@pytest.mark.parametrize("field", list(REQUIRED_FIELDS))
def test_each_missing_required_field_is_named(field: str) -> None:
    data = valid()
    del data[field]
    with pytest.raises(ValidationError) as err:
        Intake.model_validate(data)
    assert [e["loc"][0] for e in err.value.errors()] == [field]


def test_unknown_field_message_names_the_field() -> None:
    with pytest.raises(IntakeValidationError) as err:
        validate_partial({"bogus": 1})
    assert err.value.errors == {"bogus": "bogus: unknown field"}


@pytest.mark.parametrize(
    ("field", "bad"),
    [("expected_users", "5"), ("peak_multiplier", "2.0"), ("budget_ceiling_usd", True)],
)
def test_strict_types_rejected_with_field_name(field: str, bad: object) -> None:
    with pytest.raises(ValidationError):
        Intake.model_validate({**valid(), field: bad})
    with pytest.raises(IntakeValidationError) as err:
        validate_partial({field: bad})
    assert err.value.errors[field].startswith(f"{field}: ")


def test_web_schema_matches_model_bounds_and_enums() -> None:
    import json

    from tools.export_intake_schema import WEB_SCHEMA_PATH

    props = json.loads(WEB_SCHEMA_PATH.read_text())["properties"]
    assert set(props) == set(FIELD_NAMES)
    assert (props["expected_users"]["minimum"], props["expected_users"]["maximum"]) == (
        1,
        1_000_000,
    )
    assert props["requests_per_day"]["minimum"] == 0
    assert props["requests_per_day"]["maximum"] == 1_000_000_000
    assert (props["peak_multiplier"]["minimum"], props["peak_multiplier"]["maximum"]) == (1, 20)
    assert (props["budget_ceiling_usd"]["minimum"], props["budget_ceiling_usd"]["maximum"]) == (
        1,
        1_000_000,
    )
    assert props["region"]["enum"] == list(get_settings().supported_regions)
    schema = Intake.model_json_schema()
    for name in ("workload_type", "availability_target", "data_sensitivity"):
        ref = props[name].get("$ref", "").split("/")[-1]
        defs = json.loads(WEB_SCHEMA_PATH.read_text())["$defs"]
        assert defs[ref]["enum"] == schema["$defs"][ref]["enum"]
    notes = next(o for o in props["notes"]["anyOf"] if o.get("type") == "string")
    assert notes["maxLength"] == 4000
