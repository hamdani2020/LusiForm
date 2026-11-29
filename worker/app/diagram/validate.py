"""Diagram validation: is the `.drawio` file a sound draw.io document using only approved icons?

The file is parsed with `defusedxml`, which refuses DTDs and entity declarations, so a file that
tries entity expansion or an external entity is rejected instead of expanded. The checks:

1. it parses, and has the `mxfile > diagram > mxGraphModel > root` structure;
2. every cell has a unique id, and a parent that exists (the root cell `0` has none);
3. every edge has a source and a target that exist and are vertices;
4. every vertex uses an approved node shape or an approved group style.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from xml.etree.ElementTree import Element

from defusedxml import DefusedXmlException  # type: ignore[import-untyped]
from defusedxml.ElementTree import ParseError, fromstring  # type: ignore[import-untyped]

from app.diagram import icons

MAX_BYTES = 5_000_000
MAX_CELLS = 5000
_SHAPE = re.compile(r"(?:^|;)shape=([^;]+)")


@dataclass(slots=True)
class Cell:
    id: str
    parent: str | None
    vertex: bool
    edge: bool
    source: str | None
    target: str | None
    style: str
    attrs: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class Parsed:
    cells: list[Cell]
    problems: list[str]
    # Edge ids whose source or target is missing or is not a vertex.
    dangling_edges: list[str]


def parse(data: bytes) -> Parsed:
    """Parse and check a draw.io file. Never raises for a bad file: problems are returned."""
    if len(data) > MAX_BYTES:
        return Parsed([], ["The file is larger than allowed."], [])
    try:
        root = fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (DefusedXmlException, ParseError, ValueError) as exc:
        return Parsed([], [f"The file is not well-formed draw.io XML ({type(exc).__name__})."], [])

    if root.tag != "mxfile":
        return Parsed([], ["The document does not start with an mxfile element."], [])
    models = root.findall("./diagram/mxGraphModel")
    if len(models) != 1:
        return Parsed([], ["The document must hold exactly one uncompressed diagram."], [])
    container = models[0].find("root")
    if container is None:
        return Parsed([], ["The diagram has no root element."], [])

    cells: list[Cell] = []
    problems: list[str] = []
    for element in container:
        cell = _cell(element)
        if cell is None:
            problems.append(f"Unexpected element <{element.tag}> in the diagram root.")
            continue
        cells.append(cell)
    if len(cells) > MAX_CELLS:
        return Parsed([], ["The diagram has more cells than allowed."], [])

    ids = [c.id for c in cells]
    if len(set(ids)) != len(ids):
        problems.append("Two cells share the same id.")
    by_id = {c.id: c for c in cells}
    if "0" not in by_id:
        problems.append("The diagram has no root cell.")
    for cell in cells:
        if cell.id == "0":
            continue
        if cell.parent is None or cell.parent not in by_id:
            problems.append(f"Cell {cell.id} has no valid parent.")

    dangling: list[str] = []
    for cell in cells:
        if not cell.edge:
            continue
        ends = (cell.source, cell.target)
        if any(e is None or e not in by_id or not by_id[e].vertex for e in ends):
            dangling.append(cell.id)
            problems.append(f"Edge {cell.id} does not connect two existing shapes.")

    return Parsed(cells, problems + _style_problems(cells), sorted(dangling))


def _cell(element: Element) -> Cell | None:
    """A `mxCell`, or an `object` wrapping one (draw.io's way of attaching attributes)."""
    attrs: dict[str, str] = {}
    inner = element
    if element.tag == "object":
        attrs = dict(element.attrib)
        found = element.find("mxCell")
        if found is None:
            return None
        inner = found
        cell_id = attrs.get("id")
    elif element.tag == "mxCell":
        cell_id = element.get("id")
    else:
        return None
    if not cell_id:
        return None
    return Cell(
        id=cell_id,
        parent=inner.get("parent"),
        vertex=inner.get("vertex") == "1",
        edge=inner.get("edge") == "1",
        source=inner.get("source"),
        target=inner.get("target"),
        style=inner.get("style", ""),
        attrs=attrs,
    )


def _style_problems(cells: list[Cell], icon_set: icons.IconSet | None = None) -> list[str]:
    icon_set = icon_set or icons.load()
    shapes, group_styles = icon_set.approved_shapes(), icon_set.approved_group_styles()
    out: list[str] = []
    for cell in cells:
        if not cell.vertex:
            continue
        if cell.style in group_styles:
            continue
        match = _SHAPE.search(cell.style)
        if match is None or match.group(1) not in shapes:
            out.append(f"Cell {cell.id} uses a shape that is not in the approved icon set.")
    return out
