"""The SVG writer: the same layout drawn directly, on the server.

No headless draw.io, no third-party service, no scripts, no external references and no embedded
fonts (a generic font stack). Each node is a `<g>` with `data-node-id`, `data-layer` and
`data-type`, which the web app uses for selection and the layer filter. Each edge has
`data-from` and `data-to`.

Icons are the official AWS Architecture Icons from `assets/aws/`, embedded unmodified (see the
NOTICE there).
"""

from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr

from app.diagram import icons
from app.diagram.layout import GroupBox, Layout

FONT = 'font-family="Helvetica, Arial, sans-serif"'
LABEL_CHARS = 18
TILE = 56
GROUP_ICON = 32


def _q(value: object) -> str:
    return quoteattr(str(value))


def _embed(name: str, x: float, y: float, size: int) -> str:
    """An AWS icon, as published, nested at (x, y) and scaled to `size` pixels."""
    natural, inner = icons.asset_markup(name)
    return (
        f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="0 0 {natural} {natural}">'
        f"{inner}</svg>"
    )


def _group_icon(style: icons.GroupStyle, x: int, y: int) -> str:
    return _embed(style.asset, x, y, GROUP_ICON) if style.asset else ""


def _wrap(text: str, width: int = LABEL_CHARS, max_lines: int = 3) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], " ".join(lines[max_lines - 1 :])[: width - 1] + "…"]
    return lines


def _depth(group: GroupBox, by_id: dict[str, GroupBox]) -> int:
    depth, current = 0, group
    while current.parent is not None and current.parent in by_id:
        depth += 1
        current = by_id[current.parent]
    return depth


def write_svg(layout: Layout, icon_set: icons.IconSet | None = None) -> bytes:
    icon_set = icon_set or icons.load()
    by_id = {g.id: g for g in layout.groups}
    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {layout.width} {layout.height}" '
        f'width="{layout.width}" height="{layout.height}" role="img" '
        f'aria-label="Architecture diagram">',
        "<title>Architecture diagram</title>",
        '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
        'markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#545B64"/>'
        "</marker></defs>",
        f'<rect width="{layout.width}" height="{layout.height}" fill="#FFFFFF"/>',
    ]

    for group in sorted(layout.groups, key=lambda g: (_depth(g, by_id), g.id)):
        key = "az" if group.kind == "band" else icon_set.group_key(group.kind, group.tier)
        style = icon_set.groups[key]
        b = group.box
        dash = ' stroke-dasharray="6 4"' if style.dashed else ""
        opacity = ' opacity="0.55"' if not group.active else ""
        out.append(
            f"<g data-group-id={_q(group.id)} data-kind={_q(group.kind)}{opacity}>"
            f'<rect x="{b.x}" y="{b.y}" width="{b.w}" height="{b.h}" rx="4" '
            f'fill="{style.fill}" stroke="{style.stroke}" stroke-width="1.5"{dash}/>'
            f"{_group_icon(style, b.x, b.y)}"
            f'<text x="{b.x + (GROUP_ICON + 8 if style.asset else 12)}" y="{b.y + 26}" {FONT} '
            f'font-size="13" fill="{style.stroke}">{escape(group.label)}</text></g>'
        )

    for edge in layout.edges:
        points = " ".join(f"{x},{y}" for x, y in edge.points)
        out.append(
            f"<g data-edge-id={_q(edge.id)} data-from={_q(edge.source)} data-to={_q(edge.target)} "
            f'data-kind={_q(edge.kind)}><polyline points="{points}" fill="none" stroke="#545B64" '
            f'stroke-width="1.5" marker-end="url(#arrow)"/>'
        )
        if edge.label:
            mx, my = edge.points[len(edge.points) // 2]
            out.append(
                f'<text x="{mx + 6}" y="{my - 6}" {FONT} font-size="11" fill="#545B64">'
                f"{escape(edge.label)}</text>"
            )
        out.append("</g>")

    for node in layout.nodes:
        icon = icon_set.nodes[node.type]
        b = node.box
        tile_x = b.x + (b.w - TILE) // 2
        lines = _wrap(node.label)
        text = "".join(
            f'<tspan x="{b.cx}" dy="{0 if i == 0 else 14}">{escape(line)}</tspan>'
            for i, line in enumerate(lines)
        )
        inset = 4 if icon.on_tile else 0
        tile = (
            f'<rect x="{tile_x}" y="{b.y}" width="{TILE}" height="{TILE}" rx="6" fill="#FFFFFF" '
            f'stroke="#AAB7B8" stroke-width="1"/>'
            if icon.on_tile
            else ""
        )
        art = _embed(icon.asset, tile_x + inset, b.y + inset, TILE - 2 * inset)
        out.append(
            f"<g data-node-id={_q(node.id)} data-layer={_q(node.layer)} data-type={_q(node.type)}>"
            f"<title>{escape(node.label)}</title>{tile}{art}"
            f'<text x="{b.cx}" y="{b.y + TILE + 16}" text-anchor="middle" {FONT} font-size="11" '
            f'fill="#232F3E">{text}</text></g>'
        )

    out += ["</svg>", ""]
    return "\n".join(out).encode("utf-8")
