"""Render, validate and parity-check one diagram: the pure part of the diagram job."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from lusiform_common.messages import Mismatch

from app.diagram import icons, parity, validate
from app.diagram.drawio import write_drawio
from app.diagram.layout import compute_layout
from app.diagram.svg import write_svg


@dataclass(frozen=True, slots=True)
class Diagram:
    drawio: bytes
    svg: bytes
    validation_problems: list[str]
    mismatches: list[Mismatch]
    node_count: int

    @property
    def validation(self) -> str:
        return "passed" if not self.validation_problems else "failed"

    @property
    def parity(self) -> str:
        # A diagram that is not valid cannot match: its dangling edges are also mismatches.
        return "passed" if not self.mismatches and not self.validation_problems else "failed"


def build_diagram(
    graph: Mapping[str, Any],
    files: Mapping[str, bytes],
    inventory: Mapping[str, Any],
) -> Diagram:
    """Lay out `graph`, write both files, then check the written `.drawio` against the Terraform
    in `files`. Nothing here takes diagram XML or positions from anywhere else."""
    icon_set = icons.load()
    layout = compute_layout(graph, icon_set.type_labels())
    drawio = write_drawio(layout, icon_set)
    svg = write_svg(layout, icon_set)

    parsed = validate.parse(drawio)
    terraform = parity.parse_terraform(files)
    mismatches = parity.check_parity(
        view=parity.read_diagram(parsed.cells),
        terraform=terraform,
        graph=graph,
        inventory=inventory,
        dangling_edges=parsed.dangling_edges,
    )
    return Diagram(
        drawio=drawio,
        svg=svg,
        validation_problems=parsed.problems[:20],
        mismatches=mismatches,
        node_count=len(layout.nodes),
    )
