"""Shared helpers for tests that use the real startup template."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from template_tools.schema import apply_defaults, load_schema

TEMPLATES_ROOT = Path(__file__).resolve().parents[2] / "templates"
VERSION_DIR = TEMPLATES_ROOT / "startup" / "1.0.0"
FIXTURE_DIR = VERSION_DIR / "fixtures" / "params"
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


def fixture_names() -> list[str]:
    return sorted(p.stem for p in FIXTURE_DIR.glob("*.json"))


def load_fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURE_DIR / f"{name}.json").read_text())
    return data


def load_inventory() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((VERSION_DIR / "inventory.json").read_text())
    return data


def full_parameters(fixture: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The fixture's parameters with schema defaults filled in."""
    schema = load_schema(VERSION_DIR / "schema.json")
    result: dict[str, dict[str, Any]] = apply_defaults(schema, fixture["parameters"])
    return result
