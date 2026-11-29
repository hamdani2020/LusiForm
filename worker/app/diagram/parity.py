"""The parity check: do the diagram and the rendered Terraform describe the same resources?

Three independent readings are compared. The diagram is read back from the `.drawio` file (not
from the layout that wrote it), the Terraform is parsed from the rendered `.tf` files, and the
graph supplies the list of resources that are deliberately not drawn (`hidden`).

Mismatch types:

- `missing_in_diagram`: a Terraform block that is neither drawn nor listed as hidden.
- `extra_in_diagram`: a drawn resource whose Terraform block does not exist.
- `count_mismatch`: a block drawn (or hidden) a different number of times than the template
  inventory says the parameters produce.
- `edge_without_reference`: a diagram edge whose two resources have no reference between them in
  the Terraform, directly or through resources that are not drawn (and so not through the VPC,
  which everything references).
- `dangling_edge`: an edge that does not connect two existing shapes (found by validation).

Parity passes only with no mismatch of any type.

Static parsing cannot evaluate `count` or `for_each`, so the expected number of instances comes
from the template inventory evaluated against the version's parameters (`expected_count`).
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from hcl2.api import loads as hcl_loads
from lusiform_common.messages import MAX_MISMATCHES, Mismatch

from app.diagram.validate import Cell
from app.graph import expected_count

_MODULE_FILE = re.compile(r"^modules/([a-z0-9_]+)/[A-Za-z0-9_.-]+\.tf$")
_RESOURCE_REF = re.compile(r"\b(aws_[a-z0-9_]+)\.([A-Za-z_][A-Za-z0-9_-]*)")
_VAR_REF = re.compile(r"\bvar\.([A-Za-z_][A-Za-z0-9_-]*)")
_LOCAL_REF = re.compile(r"\blocal\.([A-Za-z_][A-Za-z0-9_-]*)")
_MODULE_REF = re.compile(r"\bmodule\.([a-z0-9_]+)\.([A-Za-z_][A-Za-z0-9_-]*)")
_INDEX = re.compile(r"\[[^\]]*\]$")


def base_address(address: str) -> str:
    """`module.network.aws_subnet.public[0]` -> `module.network.aws_subnet.public`."""
    return _INDEX.sub("", address)


class TerraformParseError(ValueError):
    """A rendered `.tf` file could not be parsed."""


@dataclass(slots=True)
class TerraformModel:
    blocks: set[str] = field(default_factory=set)
    # Undirected reference graph between module-qualified resource blocks.
    links: dict[str, set[str]] = field(default_factory=dict)

    def link(self, a: str, b: str) -> None:
        if a != b:
            self.links.setdefault(a, set()).add(b)
            self.links.setdefault(b, set()).add(a)


def _text(value: Any) -> str:
    """Everything an attribute value says, as one string to search for references."""
    return repr(value)


def _refs(text: str, local_refs: Mapping[str, set[str]]) -> tuple[set[str], set[str]]:
    """Resource addresses (`type.name`) and variable names mentioned in `text`, with locals
    expanded."""
    resources = {f"{t}.{n}" for t, n in _RESOURCE_REF.findall(text)}
    variables = set(_VAR_REF.findall(text))
    for name in _LOCAL_REF.findall(text):
        resources |= local_refs.get(name, set())
    return resources, variables


def parse_terraform(files: Mapping[str, bytes]) -> TerraformModel:
    """Parse a rendered project: resource blocks per module and the references between them."""
    model = TerraformModel()
    modules: dict[str, dict[str, Any]] = {}

    for path in sorted(files):
        match = _MODULE_FILE.match(path)
        if match is None:
            continue
        try:
            document = hcl_loads(files[path].decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - hcl2 raises several unrelated types
            raise TerraformParseError(f"{path} could not be parsed") from exc
        module = modules.setdefault(
            match.group(1),
            {"resources": {}, "outputs": {}, "locals": {}, "variables": set()},
        )
        for group in document.get("resource", []):
            for rtype, named in group.items():
                for name, body in named.items():
                    module["resources"][f"{rtype}.{name}"] = body
        for group in document.get("locals", []):
            for name, value in group.items():
                module["locals"][name] = value
        for group in document.get("output", []):
            for name, body in group.items():
                module["outputs"][name] = body

    # Locals may refer to resources (or to other locals); resolve them once, to a fixed point.
    for info in modules.values():
        local_refs: dict[str, set[str]] = {n: set() for n in info["locals"]}
        for _ in range(len(local_refs) + 1):
            changed = False
            for name, value in info["locals"].items():
                found, _vars = _refs(_text(value), local_refs)
                if not found <= local_refs[name]:
                    local_refs[name] |= found
                    changed = True
            if not changed:
                break
        info["local_refs"] = local_refs

    uses_var: dict[tuple[str, str], set[str]] = {}  # (module, variable) -> resource addresses
    outputs: dict[tuple[str, str], set[str]] = {}  # (module, output) -> resource addresses
    for name, info in sorted(modules.items()):
        for address, body in info["resources"].items():
            qualified = f"module.{name}.{address}"
            model.blocks.add(qualified)
            model.links.setdefault(qualified, set())
            found, variables = _refs(_text(body), info["local_refs"])
            for other in found:
                if other in info["resources"]:
                    model.link(qualified, f"module.{name}.{other}")
            for variable in variables:
                uses_var.setdefault((name, variable), set()).add(qualified)
        for output, body in info["outputs"].items():
            found, _vars = _refs(_text(body), info["local_refs"])
            outputs[(name, output)] = {
                f"module.{name}.{o}" for o in found if o in info["resources"]
            }

    # The root module's wiring: `variable = module.<source>.<output>`.
    root = files.get("main.tf")
    if root is not None:
        try:
            document = hcl_loads(root.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise TerraformParseError("main.tf could not be parsed") from exc
        for group in document.get("module", []):
            for dest, body in group.items():
                for argument, value in body.items():
                    for source, output in _MODULE_REF.findall(_text(value)):
                        for user in uses_var.get((dest, argument), set()):
                            for produced in outputs.get((source, output), set()):
                                model.link(user, produced)
    return model


# --- the check ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiagramView:
    """What the diagram file says, read back from its cells."""

    drawn: dict[str, int]  # block address -> number of drawn cells
    nodes: dict[str, str]  # node id -> block address
    edges: list[tuple[str, str, str]]  # (cell id, source node id, target node id)
    # Edges that end on something other than a resource node (a group, or a shape with no id).
    stray_edges: list[str] = field(default_factory=list)


def read_diagram(cells: Iterable[Cell]) -> DiagramView:
    drawn: dict[str, int] = {}
    nodes: dict[str, str] = {}
    by_cell: dict[str, Cell] = {}
    for cell in cells:
        by_cell[cell.id] = cell
        address = cell.attrs.get("tf_address")
        if cell.vertex and address:
            block = base_address(address)
            drawn[block] = drawn.get(block, 0) + 1
            node_id = cell.attrs.get("lusiform_node_id")
            if node_id:
                nodes[node_id] = block
    edges: list[tuple[str, str, str]] = []
    stray: list[str] = []
    for cell in cells:
        if not cell.edge or cell.source is None or cell.target is None:
            continue
        src, dst = by_cell.get(cell.source), by_cell.get(cell.target)
        a = src.attrs.get("lusiform_node_id") if src else None
        b = dst.attrs.get("lusiform_node_id") if dst else None
        if a and b:
            edges.append((cell.id, a, b))
        elif src is not None and dst is not None:
            stray.append(cell.id)  # missing endpoints are reported as dangling by validation
    return DiagramView(drawn, nodes, sorted(edges), sorted(stray))


def _connected(model: TerraformModel, start: str, goal: str, passable: set[str]) -> bool:
    """Whether `goal` is reachable from `start` through blocks in `passable` only."""
    seen, queue = {start}, deque([start])
    while queue:
        current = queue.popleft()
        for other in sorted(model.links.get(current, ())):
            if other == goal:
                return True
            if other in passable and other not in seen:
                seen.add(other)
                queue.append(other)
    return False


def expected_blocks(
    inventory: Mapping[str, Any], modules: Mapping[str, Mapping[str, Any]]
) -> dict[str, tuple[int, bool]]:
    """Block address -> (expected instances, whether the block is optional) for the version."""
    out: dict[str, tuple[int, bool]] = {}
    for entry in inventory["resources"]:
        count, optional = expected_count(entry, modules)
        out[f"module.{entry['module']}.{entry['address']}"] = (count, optional is not None)
    return out


def check_parity(
    *,
    view: DiagramView,
    terraform: TerraformModel,
    graph: Mapping[str, Any],
    inventory: Mapping[str, Any],
    dangling_edges: Iterable[str] = (),
) -> list[Mismatch]:
    found: list[Mismatch] = []
    hidden = {str(h["address"]): h for h in graph["hidden"]}
    expected = expected_blocks(inventory, graph["modules"])
    drawn = view.drawn

    def module_of(block: str) -> str:
        return block.split(".")[1] if block.startswith("module.") else "root"

    for block in sorted(terraform.blocks):
        if block not in drawn and block not in hidden:
            found.append(
                Mismatch(
                    type="missing_in_diagram",
                    subject=block,
                    where=f"terraform (module {module_of(block)})",
                )
            )
    for block in sorted(drawn):
        if block not in terraform.blocks:
            found.append(Mismatch(type="extra_in_diagram", subject=block, where="diagram"))

    for block in sorted(set(drawn) | set(hidden)):
        if block not in expected:
            continue
        want, optional = expected[block]
        have = drawn.get(block, 0) if block in drawn else int(hidden[block].get("count", 1))
        if (optional and have > 1) or (not optional and have != want):
            found.append(
                Mismatch(
                    type="count_mismatch",
                    subject=f"{block}: {have} drawn or listed, {want} expected",
                    where="both",
                )
            )

    passable = set(hidden) | {
        base_address(str(g["tf_address"]))
        for g in graph["groups"]
        if g.get("kind") == "subnet" and g.get("tf_address")
    }
    for _cell_id, source, target in view.edges:
        a, b = view.nodes.get(source), view.nodes.get(target)
        if a is None or b is None:
            continue
        if not _connected(terraform, a, b, passable - {a, b}):
            found.append(
                Mismatch(
                    type="edge_without_reference",
                    subject=f"{a} -> {b}",
                    where="diagram",
                )
            )

    for cell_id in view.stray_edges:
        found.append(Mismatch(type="dangling_edge", subject=cell_id, where="diagram"))
    for cell_id in dangling_edges:
        found.append(Mismatch(type="dangling_edge", subject=cell_id, where="diagram"))
    return found[:MAX_MISMATCHES]
