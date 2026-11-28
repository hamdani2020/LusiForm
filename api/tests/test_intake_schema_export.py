"""The web app's committed intake schema must match the API's model (Requirement 2.4)."""

import json

from tools.export_intake_schema import WEB_SCHEMA_PATH, render_schema


def test_web_copy_matches_api_schema() -> None:
    assert WEB_SCHEMA_PATH.exists(), (
        "web intake schema missing; run: docker compose run --rm api "
        "python -m tools.export_intake_schema"
    )
    assert WEB_SCHEMA_PATH.read_text() == render_schema(), (
        "web intake schema is stale; run: docker compose run --rm api "
        "python -m tools.export_intake_schema"
    )


def test_schema_lists_eight_required_fields_and_regions() -> None:
    schema = json.loads(render_schema())
    assert len(schema["required"]) == 8
    assert "notes" not in schema["required"]
    assert schema["properties"]["region"]["enum"] == ["us-east-1", "us-west-2", "eu-west-1"]
