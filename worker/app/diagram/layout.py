"""The fixed layout: positions and sizes of every group, node and edge, from the graph alone.

One algorithm, no search, no randomness and no input but the graph, so the same graph always
gives the same boxes. Every coordinate and size is an integer on a 10-pixel grid.

Structure (top to bottom, absolute coordinates):

- The **region** container fills the canvas.
- Inside it, the **VPC**. At its top, one row per layer of the nodes that belong to the VPC itself
  (the internet gateway and load balancer, then a service that spans zones). Below that, one
  **column per Availability Zone** in name order, each holding its subnets in tier order
  (public, private, data). A zone the workload does not use still shows its subnets, empty.
- Below the VPC, a **monitoring band** for the nodes that belong to the region (log groups, KMS
  keys, IAM roles), in rows of at most six.

Inside a row, nodes sit left to right ordered by node type, then by id. Edges are orthogonal
paths with fixed waypoints computed from the two node boxes.

The design draws the edge nodes in a band above the VPC. They belong to the VPC in the graph, so
they are drawn at the top of the VPC box instead; every node is then inside its own group.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

GRID = 10
NODE_W = 120
NODE_H = 100
GAP = 40
PAD = 20
HEADER = 40
# The monitoring band's header is taller: edges between its nodes run above them, in lanes.
BAND_HEADER = 140
LANE = 10
SUBNET_MIN_W = 200
MAX_PER_ROW = 6
BAND_PER_ROW = 8
GUTTER = 120  # clear space at each side of the VPC, for edges that leave it
SUBNET_MAX_PER_ROW = 3

LAYER_ORDER = ("edge", "compute", "data", "monitoring")
TIER_ORDER = ("public", "private", "data")
NODE_TYPE_ORDER = (
    "internet_gateway",
    "load_balancer",
    "nat_gateway",
    "ecs_service",
    "rds_instance",
    "log_group",
    "kms_key",
    "iam_role",
)


def snap(value: int) -> int:
    """Round down to the grid."""
    return value // GRID * GRID


@dataclass(frozen=True, slots=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    def contains(self, other: Box) -> bool:
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.x + other.w <= self.x + self.w
            and other.y + other.h <= self.y + self.h
        )

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2


@dataclass(frozen=True, slots=True)
class GroupBox:
    id: str
    kind: str  # region, vpc, az, subnet
    label: str
    parent: str | None
    box: Box
    tier: str | None = None
    active: bool = True
    tf_address: str | None = None


@dataclass(frozen=True, slots=True)
class NodeBox:
    id: str
    type: str
    layer: str
    group: str
    label: str
    tf_address: str
    box: Box


@dataclass(frozen=True, slots=True)
class EdgeRoute:
    id: str
    source: str
    target: str
    kind: str
    label: str | None
    points: tuple[tuple[int, int], ...]  # absolute, including both ends


@dataclass(slots=True)
class Layout:
    width: int
    height: int
    groups: list[GroupBox] = field(default_factory=list)
    nodes: list[NodeBox] = field(default_factory=list)
    edges: list[EdgeRoute] = field(default_factory=list)

    def group(self, group_id: str) -> GroupBox:
        return next(g for g in self.groups if g.id == group_id)


class LayoutError(ValueError):
    """The graph cannot be laid out (for example a node names a group that does not exist)."""


def _row_width(count: int) -> int:
    return count * NODE_W + max(count - 1, 0) * GAP + 2 * PAD


def _rows(count: int, per_row: int) -> int:
    return max((count + per_row - 1) // per_row, 0)


def _stack_height(rows: int) -> int:
    return rows * NODE_H + max(rows - 1, 0) * GAP


def _type_key(node: Mapping[str, Any]) -> tuple[int, str]:
    kind = str(node["type"])
    index = NODE_TYPE_ORDER.index(kind) if kind in NODE_TYPE_ORDER else len(NODE_TYPE_ORDER)
    return index, str(node["id"])


def _name(tf_address: str) -> str:
    return tf_address.split("[", 1)[0].rsplit(".", 1)[-1]


def node_label(node: Mapping[str, Any], type_labels: Mapping[str, str], repeated: set[str]) -> str:
    base = type_labels.get(str(node["type"]), str(node["type"]))
    if str(node["type"]) in repeated:
        return f"{base} ({_name(str(node['tf_address']))})"
    return base


def _place_row(
    nodes: list[Mapping[str, Any]],
    container: Box,
    top: int,
    per_row: int,
) -> dict[str, Box]:
    """Place `nodes` in rows inside `container`, each row centred, starting at `top`."""
    out: dict[str, Box] = {}
    for start in range(0, len(nodes), per_row):
        chunk = nodes[start : start + per_row]
        width = _row_width(len(chunk)) - 2 * PAD
        x = snap(container.x + (container.w - width) // 2)
        y = top + (start // per_row) * (NODE_H + GAP)
        for i, node in enumerate(chunk):
            out[str(node["id"])] = Box(x + i * (NODE_W + GAP), y, NODE_W, NODE_H)
    return out


def compute_layout(graph: Mapping[str, Any], type_labels: Mapping[str, str]) -> Layout:
    """Lay out `graph` (a `lusiform.graph/1` document). Pure: same graph, same layout."""
    groups = {str(g["id"]): g for g in graph["groups"]}
    nodes = list(graph["nodes"])
    for node in nodes:
        if str(node["group"]) not in groups:
            raise LayoutError(f"node {node['id']} names an unknown group")

    by_group: dict[str, list[Mapping[str, Any]]] = {}
    for node in sorted(nodes, key=_type_key):
        by_group.setdefault(str(node["group"]), []).append(node)

    type_counts: dict[str, int] = {}
    for node in nodes:
        type_counts[str(node["type"])] = type_counts.get(str(node["type"]), 0) + 1
    repeated = {t for t, n in type_counts.items() if n > 1}

    region = next((g for g in groups.values() if g["kind"] == "region"), None)
    vpc = next((g for g in groups.values() if g["kind"] == "vpc"), None)
    if region is None or vpc is None:
        raise LayoutError("the graph has no region or no VPC")
    azs = sorted((g for g in groups.values() if g["kind"] == "az"), key=lambda g: str(g["name"]))

    def subnets_of(az_id: str) -> list[Mapping[str, Any]]:
        found = [g for g in groups.values() if g["kind"] == "subnet" and g["parent"] == az_id]
        return sorted(
            found,
            key=lambda g: (
                TIER_ORDER.index(g["tier"]) if g["tier"] in TIER_ORDER else len(TIER_ORDER),
                str(g["id"]),
            ),
        )

    # --- sizes, bottom up -------------------------------------------------------------------
    subnet_w: dict[str, int] = {}
    subnet_h: dict[str, int] = {}
    for az in azs:
        for subnet in subnets_of(str(az["id"])):
            count = len(by_group.get(str(subnet["id"]), []))
            per_row = min(count, SUBNET_MAX_PER_ROW) or 1
            subnet_w[str(subnet["id"])] = max(SUBNET_MIN_W, _row_width(per_row))
            rows = _rows(count, SUBNET_MAX_PER_ROW)
            subnet_h[str(subnet["id"])] = HEADER + (_stack_height(rows) if rows else 0) + 2 * PAD

    tiers = [t for t in TIER_ORDER if any(g.get("tier") == t for g in groups.values())]
    tier_h = {
        tier: max(
            (
                subnet_h[str(s["id"])]
                for az in azs
                for s in subnets_of(str(az["id"]))
                if s["tier"] == tier
            ),
            default=0,
        )
        for tier in tiers
    }
    column_w = {
        str(az["id"]): max((subnet_w[str(s["id"])] for s in subnets_of(str(az["id"]))), default=0)
        + 2 * PAD
        for az in azs
    }
    az_h = HEADER + sum(tier_h.values()) + GAP * max(len(tiers) - 1, 0) + 2 * PAD

    vpc_rows: list[list[Mapping[str, Any]]] = []
    vpc_nodes = by_group.get(str(vpc["id"]), [])
    for layer in LAYER_ORDER:
        row = [n for n in vpc_nodes if n["layer"] == layer]
        if row:
            vpc_rows.append(row)
    vpc_nodes_w = max((_row_width(min(len(r), MAX_PER_ROW)) for r in vpc_rows), default=0)
    vpc_rows_h = sum(
        _stack_height(_rows(len(r), MAX_PER_ROW)) + GAP for r in vpc_rows
    )  # each row is followed by a gap

    columns_w = sum(column_w.values()) + GAP * max(len(azs) - 1, 0)
    vpc_w = max(columns_w, vpc_nodes_w - 2 * PAD) + 2 * PAD
    vpc_h = HEADER + vpc_rows_h + az_h + PAD

    region_nodes = by_group.get(str(region["id"]), [])
    band_w = _row_width(min(len(region_nodes), BAND_PER_ROW)) if region_nodes else 0
    band_h = (
        BAND_HEADER + _stack_height(_rows(len(region_nodes), BAND_PER_ROW)) + PAD
        if region_nodes
        else 0
    )
    region_w = max(vpc_w, band_w) + 2 * GUTTER
    region_h = HEADER + vpc_h + (GAP + band_h if band_h else 0) + PAD

    # --- positions, top down ----------------------------------------------------------------
    layout = Layout(width=region_w, height=region_h)
    boxes: dict[str, Box] = {}

    def add_group(g: Mapping[str, Any], box: Box, label: str) -> None:
        boxes[str(g["id"])] = box
        layout.groups.append(
            GroupBox(
                id=str(g["id"]),
                kind=str(g["kind"]),
                label=label,
                parent=None if g["parent"] is None else str(g["parent"]),
                box=box,
                tier=g.get("tier"),
                active=bool(g.get("active", True)),
                tf_address=g.get("tf_address"),
            )
        )

    add_group(region, Box(0, 0, region_w, region_h), str(region.get("name", "Region")))
    vpc_x = snap((region_w - vpc_w) // 2)
    vpc_box = Box(vpc_x, HEADER, vpc_w, vpc_h)
    add_group(vpc, vpc_box, "VPC")

    placed: dict[str, Box] = {}
    y = vpc_box.y + HEADER
    for row in vpc_rows:
        placed.update(_place_row(row, vpc_box, y, MAX_PER_ROW))
        y += _stack_height(_rows(len(row), MAX_PER_ROW)) + GAP

    az_y = y
    x = snap(vpc_box.x + (vpc_w - columns_w) // 2)
    for az in azs:
        az_id = str(az["id"])
        az_box = Box(x, az_y, column_w[az_id], az_h)
        suffix = "" if az.get("active", True) else " (not used by the workload)"
        add_group(az, az_box, f"{az['name']}{suffix}")
        sub_y = az_y + HEADER
        for tier in tiers:
            for subnet in subnets_of(az_id):
                if subnet["tier"] != tier:
                    continue
                sub_box = Box(az_box.x + PAD, sub_y, column_w[az_id] - 2 * PAD, tier_h[tier])
                add_group(subnet, sub_box, f"{str(tier).capitalize()} subnet")
                placed.update(
                    _place_row(
                        by_group.get(str(subnet["id"]), []),
                        sub_box,
                        sub_box.y + HEADER,
                        SUBNET_MAX_PER_ROW,
                    )
                )
            sub_y += tier_h[tier] + GAP
        x += column_w[az_id] + GAP

    if region_nodes:
        band = Box(snap((region_w - band_w) // 2), vpc_box.y + vpc_h + GAP, band_w, band_h)
        placed.update(_place_row(region_nodes, band, band.y + BAND_HEADER, BAND_PER_ROW))
        layout.groups.append(
            GroupBox("monitoring-band", "band", "Monitoring", str(region["id"]), band)
        )

    for node in sorted(nodes, key=lambda n: str(n["id"])):
        layout.nodes.append(
            NodeBox(
                id=str(node["id"]),
                type=str(node["type"]),
                layer=str(node["layer"]),
                group=str(node["group"]),
                label=node_label(node, type_labels, repeated),
                tf_address=str(node["tf_address"]),
                box=placed[str(node["id"])],
            )
        )

    # --- edges ------------------------------------------------------------------------------
    node_boxes = {n.id: n.box for n in layout.nodes}
    in_band = {n.id for n in layout.nodes if n.group == str(region["id"])}
    lanes: dict[tuple[str, int], int] = {}

    def next_lane(key: tuple[str, int]) -> int:
        lanes[key] = lanes.get(key, -1) + 1
        return lanes[key]

    centre = region_w // 2
    for edge in graph["edges"]:
        source_id, target_id = str(edge["from"]), str(edge["to"])
        src, dst = node_boxes[source_id], node_boxes[target_id]
        port = edge.get("port")
        if target_id in in_band:
            lane = next_lane((("band"), dst.y))
            if source_id in in_band:
                points = _route_above(src, dst, dst.y - 2 * GRID - lane * LANE)
            else:
                left = dst.cx < centre
                side = next_lane(("gutter-left" if left else "gutter-right", 0))
                gutter = (
                    vpc_box.x - 2 * GRID - side * LANE
                    if left
                    else (vpc_box.x + vpc_box.w + 2 * GRID + side * LANE)
                )
                jog = src.y + src.h + GRID + next_lane((source_id, 0)) * LANE
                points = _route_via_gutter(src, dst, jog, gutter, dst.y - 2 * GRID - lane * LANE)
        elif _overlaps_rows(src, dst):
            lane = next_lane(("row", min(src.y, dst.y)))
            points = _route_above(src, dst, min(src.y, dst.y) - 2 * GRID - lane * LANE)
        else:
            lane = next_lane((source_id, 1 if dst.y > src.y else 2))
            points = _route(src, dst, lane)
        layout.edges.append(
            EdgeRoute(
                id=f"edge:{source_id}:{target_id}:{edge['kind']}",
                source=source_id,
                target=target_id,
                kind=str(edge["kind"]),
                label=None if port is None else str(port),
                points=points,
            )
        )
    layout.edges.sort(key=lambda e: e.id)
    return layout


def _route_above(src: Box, dst: Box, y: int) -> tuple[tuple[int, int], ...]:
    """Out of the top of `src`, along `y`, into the top of `dst`."""
    return ((src.cx, src.y), (src.cx, y), (dst.cx, y), (dst.cx, dst.y))


def _route_via_gutter(
    src: Box, dst: Box, jog: int, gutter: int, lane_y: int
) -> tuple[tuple[int, int], ...]:
    """Leave `src` downwards, cross to the clear gutter beside the VPC at `jog`, run down the
    gutter, then along `lane_y` above the destination row and into the top of `dst`. The long
    vertical run is outside the VPC, so it never crosses a subnet or a label."""
    return (
        (src.cx, src.y + src.h),
        (src.cx, jog),
        (gutter, jog),
        (gutter, lane_y),
        (dst.cx, lane_y),
        (dst.cx, dst.y),
    )


def _overlaps_rows(a: Box, b: Box) -> bool:
    return not (a.y + a.h <= b.y or b.y + b.h <= a.y)


def _route(src: Box, dst: Box, lane: int = 0) -> tuple[tuple[int, int], ...]:
    """An orthogonal path with fixed waypoints, kept in the clear channels around nodes.

    - Target below: leave the bottom of the source, jog sideways just under the source's label
      (one lane lower for each further edge from that source), then drop to the target's top.
    - Target above: the mirror image, jogging just above the source.
    - Same row: leave the top of the source, run above the row in the edge's own lane, and come
      down into the top of the target, so the path never crosses another node in the row.
    """
    if _overlaps_rows(src, dst):
        y = min(src.y, dst.y) - 2 * GRID - lane * LANE
        return ((src.cx, src.y), (src.cx, y), (dst.cx, y), (dst.cx, dst.y))
    if src.y + src.h <= dst.y:
        y = min(src.y + src.h + GRID + lane * LANE, dst.y - GRID)
        return ((src.cx, src.y + src.h), (src.cx, y), (dst.cx, y), (dst.cx, dst.y))
    y = max(src.y - GRID - lane * LANE, dst.y + dst.h + GRID)
    return ((src.cx, src.y), (src.cx, y), (dst.cx, y), (dst.cx, dst.y + dst.h))
