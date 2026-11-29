"""The approved icon set (`icons.json`): which draw.io shapes and group styles a diagram may use."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

ICONS_PATH = Path(__file__).with_name("icons.json")


@dataclass(frozen=True, slots=True)
class NodeIcon:
    type: str
    shape: str
    label: str
    asset: str  # file in assets/aws/
    color: str  # the draw.io line colour
    on_tile: bool  # a resource icon: glyph only, so drawn on a white tile


@dataclass(frozen=True, slots=True)
class GroupStyle:
    key: str
    style: str
    stroke: str
    fill: str
    dashed: bool
    asset: str | None = None  # the AWS group icon drawn in the corner, if the group has one


@dataclass(frozen=True, slots=True)
class IconSet:
    nodes: dict[str, NodeIcon]
    groups: dict[str, GroupStyle]
    node_style: str

    def type_labels(self) -> dict[str, str]:
        return {t: i.label for t, i in self.nodes.items()}

    def style_for_node(self, node_type: str) -> str:
        icon = self.nodes[node_type]
        return f"shape={icon.shape};" + self.node_style.format(color=icon.color)

    def group_key(self, kind: str, tier: str | None) -> str:
        if kind == "subnet":
            return f"subnet_{tier}" if f"subnet_{tier}" in self.groups else "subnet_private"
        return kind

    def approved_shapes(self) -> set[str]:
        return {i.shape for i in self.nodes.values()}

    def approved_group_styles(self) -> set[str]:
        return {g.style for g in self.groups.values()}


@lru_cache
def load(path: Path = ICONS_PATH) -> IconSet:
    data: dict[str, Any] = json.loads(path.read_text())
    return IconSet(
        nodes={t: NodeIcon(t, **v) for t, v in data["nodes"].items()},
        groups={k: GroupStyle(k, **v) for k, v in data["groups"].items()},
        node_style=str(data["node_style"]),
    )


ASSET_DIR = Path(__file__).with_name("assets") / "aws"
_PROLOG = re.compile(r"<\?xml[^>]*\?>")
_OUTER = re.compile(r"<svg\b[^>]*>(.*)</svg>", re.S)
_TITLE = re.compile(r"<title>.*?</title>", re.S)
_ID = re.compile(r'\s+id="[^"]*"')


@lru_cache
def asset_markup(name: str) -> tuple[int, str]:
    """The drawing inside an AWS icon file, and its square size (48 or 32).

    The artwork is used as is: only the XML prolog, the outer `<svg>` tag, the `<title>` and `id`
    attributes are dropped, so it can be nested in the diagram and used more than once without
    duplicate ids. Nothing is recoloured or redrawn.
    """
    text = (ASSET_DIR / name).read_text(encoding="utf-8")
    size = int(re.search(r'viewBox="0 0 (\d+) \d+"', text).group(1))  # type: ignore[union-attr]
    inner = _OUTER.search(_PROLOG.sub("", text)).group(1)  # type: ignore[union-attr]
    inner = _ID.sub("", _TITLE.sub("", inner))
    return size, re.sub(r">\s+<", "><", inner.strip())
