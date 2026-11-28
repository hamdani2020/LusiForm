"""The api's vendored parameter validator must match the template's original."""

from pathlib import Path

import pytest

import app.parameter_schema as vendored

VENDOR_HEADER_LINES = 3


def _original() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "templates" / "template_tools" / "schema.py"
        if candidate.exists():
            return candidate
    app_candidate = Path("/app/templates/template_tools/schema.py")
    return app_candidate if app_candidate.exists() else None


def test_vendored_validator_matches_the_template_tools_original() -> None:
    original = _original()
    if original is None:
        pytest.skip("templates/ is not mounted in this container")
    copy_lines = Path(vendored.__file__).read_text().splitlines(keepends=True)
    assert "".join(copy_lines[VENDOR_HEADER_LINES:]) == original.read_text(), (
        "api/app/parameter_schema.py drifted from templates/template_tools/schema.py; "
        "copy the original over it, keeping the three-line header"
    )
