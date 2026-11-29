"""Graph build and render stay well inside the 5 s budget (NFR 1)."""

from __future__ import annotations

import time

import pytest

from app.graph import build_graph, canonical_bytes
from app.render import build_manifest, render_project
from tests.templates_support import (
    VERSION_DIR,
    fixture_names,
    full_parameters,
    load_fixture,
    load_inventory,
)

BUDGET_SECONDS = 5.0


@pytest.mark.parametrize("name", fixture_names())
def test_graph_render_and_manifest_take_under_five_seconds(name: str) -> None:
    fixture = load_fixture(name)
    started = time.perf_counter()
    graph = build_graph(
        load_inventory(),
        full_parameters(fixture),
        region=fixture["region"],
        template_version="1.0.0",
    )
    files = render_project(
        graph,
        VERSION_DIR,
        name_prefix=fixture["name_prefix"],
        project_name=fixture["project_name"],
        customer_name=fixture["customer_name"],
    )
    build_manifest(graph, files)
    canonical_bytes(graph)
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_SECONDS, f"{name}: {elapsed:.2f}s"
