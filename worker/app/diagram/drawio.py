"""The draw.io writer: an uncompressed `mxfile` from a layout.

Deterministic: cells come in a fixed order (groups from the outside in, then nodes, then edges),
ids are derived from graph ids, attribute order is fixed, and nothing about the build (time, host,
user) is written. Nodes and groups carry `lusiform_node_id` / `lusiform_group_id`, `tf_address`
and `layer` attributes; the validator and the parity check read those back from the file.

Nodes and subnets are children of their group cell, so their geometry is relative to the group.
Edges are children of the root layer with absolute waypoints.
"""

from __future__ import annotations

from xml.sax.saxutils import quoteattr

from app.diagram import icons
from app.diagram.layout import Box, GroupBox, Layout

ROOT_LAYER = "1"
EDGE_STYLE = (
    "edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;html=1;endArrow=block;"
    "endFill=1;strokeColor=#545B64;strokeWidth=1.5;fontSize=11;"
)


def group_cell_id(group_id: str) -> str:
    return f"group:{group_id}"


def node_cell_id(node_id: str) -> str:
    return f"node:{node_id}"


def _q(value: object) -> str:
    return quoteattr(str(value))


def _geometry(box: Box, origin: Box | None) -> str:
    x = box.x - (origin.x if origin else 0)
    y = box.y - (origin.y if origin else 0)
    return f'<mxGeometry x="{x}" y="{y}" width="{box.w}" height="{box.h}" as="geometry"/>'


def _depth(group: GroupBox, by_id: dict[str, GroupBox]) -> int:
    depth, current = 0, group
    while current.parent is not None and current.parent in by_id:
        depth += 1
        current = by_id[current.parent]
    return depth


def write_drawio(layout: Layout, icon_set: icons.IconSet | None = None) -> bytes:
    icon_set = icon_set or icons.load()
    by_id = {g.id: g for g in layout.groups}
    lines: list[str] = [
        '<mxfile compressed="false">',
        '  <diagram id="architecture" name="Architecture">',
        f'    <mxGraphModel dx="0" dy="0" grid="1" gridSize="10" guides="1" tooltips="1" '
        f'connect="0" arrows="1" fold="0" page="0" pageScale="1" '
        f'pageWidth="{layout.width}" pageHeight="{layout.height}" math="0" shadow="0">',
        "      <root>",
        '        <mxCell id="0"/>',
        f'        <mxCell id="{ROOT_LAYER}" parent="0"/>',
    ]

    for group in sorted(layout.groups, key=lambda g: (_depth(g, by_id), g.id)):
        parent = by_id.get(group.parent) if group.parent else None
        key = icon_set.group_key("band" if group.kind == "band" else group.kind, group.tier)
        # The monitoring band is a plain labelled container drawn like an Availability Zone.
        style = icon_set.groups["az" if group.kind == "band" else key].style
        attrs = (
            f"label={_q(group.label)} id={_q(group_cell_id(group.id))} "
            f"lusiform_group_id={_q(group.id)}"
        )
        if group.tf_address:
            attrs += f" tf_address={_q(group.tf_address)}"
        attrs += f" kind={_q(group.kind)}"
        lines += [
            f"        <object {attrs}>",
            f'          <mxCell style={_q(style)} vertex="1" '
            f"parent={_q(group_cell_id(parent.id) if parent else ROOT_LAYER)}>",
            f"            {_geometry(group.box, parent.box if parent else None)}",
            "          </mxCell>",
            "        </object>",
        ]

    for node in layout.nodes:
        parent = by_id[node.group]
        lines += [
            f"        <object label={_q(node.label)} id={_q(node_cell_id(node.id))} "
            f"lusiform_node_id={_q(node.id)} tf_address={_q(node.tf_address)} "
            f"layer={_q(node.layer)} node_type={_q(node.type)}>",
            f'          <mxCell style={_q(icon_set.style_for_node(node.type))} vertex="1" '
            f"parent={_q(group_cell_id(parent.id))}>",
            f"            {_geometry(node.box, parent.box)}",
            "          </mxCell>",
            "        </object>",
        ]

    for edge in layout.edges:
        label = "" if edge.label is None else edge.label
        lines += [
            f'        <mxCell id={_q(edge.id)} value={_q(label)} style={_q(EDGE_STYLE)} edge="1" '
            f'parent="{ROOT_LAYER}" source={_q(node_cell_id(edge.source))} '
            f"target={_q(node_cell_id(edge.target))}>",
            '          <mxGeometry relative="1" as="geometry">',
            '            <Array as="points">',
            *[f'              <mxPoint x="{x}" y="{y}"/>' for x, y in edge.points[1:-1]],
            "            </Array>",
            "          </mxGeometry>",
            "        </mxCell>",
        ]

    lines += ["      </root>", "    </mxGraphModel>", "  </diagram>", "</mxfile>", ""]
    return "\n".join(lines).encode("utf-8")
