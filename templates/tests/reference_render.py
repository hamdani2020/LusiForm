"""Adapter from template tests to the real renderer. TEST ONLY.

The template tests used to carry their own renderer so the template could be validated before
the real one existed. The real renderer now lives in the worker (`worker/app/render.py`, built
from an architecture graph by `worker/app/graph.py`), and this module is a thin adapter over it:
it keeps the call shape the template tests use (`render_project(version_dir, params, ...)`) and
builds the graph first, so every template test now exercises the code that ships.

The golden files in `startup/<version>/fixtures/golden/` were written by the earlier reference
renderer. The real renderer matches them byte for byte (`worker/tests/test_render.py`), which
is what proves the two agree.

The worker package is found through `pythonpath` in `templates/pytest.ini`; the template suite
runs in the worker container.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.graph import build_graph
from app.render import (
    CONTEXT_NAMES,
    ROOT_TEMPLATES,
    environment,
    escape_markdown,
)
from app.render import build_context as _build_context
from app.render import render_project as _render_project

from template_tools.schema import apply_defaults, load_schema, validate_parameters

__all__ = [
    "CONTEXT_NAMES",
    "ROOT_TEMPLATES",
    "build_context",
    "environment",
    "escape_markdown",
    "render_project",
    "write_project",
]


def _graph(version_dir: Path, params: dict[str, Any], region: str) -> dict[str, Any]:
    """Validate the parameters against the schema and build the graph for them."""
    schema = load_schema(version_dir / "schema.json")
    full = apply_defaults(schema, params)
    errors = validate_parameters(schema, full)
    if errors:
        raise ValueError("; ".join(e.message for e in errors))
    meta = json.loads((version_dir / "template.json").read_text())
    inventory = json.loads((version_dir / "inventory.json").read_text())
    return build_graph(inventory, full, region=region, template_version=meta["version"])


def build_context(
    version_dir: Path,
    params: dict[str, Any],
    *,
    region: str = "us-east-1",
    name_prefix: str = "lf-0a1b2c3d",
    project_name: str = "Example project",
    customer_name: str = "Example customer",
) -> dict[str, Any]:
    return _build_context(
        _graph(version_dir, params, region),
        version_dir,
        name_prefix=name_prefix,
        project_name=project_name,
        customer_name=customer_name,
    )


def render_project(
    version_dir: Path,
    params: dict[str, Any],
    *,
    region: str = "us-east-1",
    name_prefix: str = "lf-0a1b2c3d",
    project_name: str = "Example project",
    customer_name: str = "Example customer",
) -> dict[str, bytes]:
    """Render the project: root files plus the module `.tf` files, as `{path: bytes}`."""
    return _render_project(
        _graph(version_dir, params, region),
        version_dir,
        name_prefix=name_prefix,
        project_name=project_name,
        customer_name=customer_name,
    )


def write_project(files: dict[str, bytes], destination: Path) -> None:
    """Write a rendered project to disk."""
    for relative, content in files.items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
