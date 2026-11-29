"""The architecture graph: one model behind both the Terraform project and the diagram.

`build_graph` is a pure function of the template inventory, the template parameters, the
region and the template version. It does no I/O, reads no clock and uses no randomness, so the
same inputs always give the same graph and the same bytes (`canonical_bytes`).

Shape (`schema` is `lusiform.graph/1`)::

    {
      "schema": "lusiform.graph/1", "template": "startup", "template_version": "1.0.0",
      "region": "us-east-1",
      "groups":  [{id, kind, parent, tf_address?, tier?, az?, active?}],
      "nodes":   [{id, type, layer, group, tf_address, attributes, pricing}],
      "edges":   [{from, to, kind, port?}],
      "hidden":  [{address, type, count | optional}],
      "modules": {"network": {...}, "compute": {...}, ...}    # the module inputs
    }

Every Terraform resource the project creates appears exactly once: as a node, as a group
(the VPC and the subnets) or in `hidden` (route table associations, KMS aliases, ...). A test
checks this against the inventory, so the diagram's parity check can account for every
resource. Consultants never edit a graph; it is only ever built from parameters.

The template creates no NAT gateway, so none appears. With `az_count` of 2 the database is
Multi-AZ, which is the `multi_az` attribute of its single node rather than a second node: the
standby has no Terraform address of its own.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

SCHEMA = "lusiform.graph/1"

Graph = dict[str, Any]
Params = Mapping[str, Mapping[str, Any]]

# The template always creates subnets in two zones; `az_count` decides which ones run the
# workload. Zone suffixes follow the template's `availability_zones` local.
ZONE_SUFFIXES = ("a", "b")
LAYERS = ("edge", "compute", "data", "monitoring")

# Layer of every drawn resource, by Terraform address within its module. The inventory does
# not record layers (a published template version is frozen), so the table lives here; a test
# fails if a node in the inventory has no entry.
LAYER_BY_ADDRESS: dict[str, str] = {
    "network.aws_internet_gateway.this": "edge",
    "compute.aws_lb.this": "edge",
    "compute.aws_ecs_service.app": "compute",
    "database.aws_db_instance.this": "data",
    "database.aws_kms_key.database": "data",
    "monitoring.aws_kms_key.logs": "monitoring",
    "monitoring.aws_cloudwatch_log_group.ecs": "monitoring",
    "monitoring.aws_cloudwatch_log_group.flow_logs": "monitoring",
    "iam.aws_iam_role.task_execution": "compute",
    "iam.aws_iam_role.task": "compute",
    "iam.aws_iam_role.flow_logs": "monitoring",
    "iam.aws_iam_role.rds_monitoring": "data",
}

# Connections between drawn resources: (from, to, kind, port). Keys are "<module>.<address>".
EDGES: tuple[tuple[str, str, str, int | None], ...] = (
    ("network.aws_internet_gateway.this", "compute.aws_lb.this", "traffic", None),
    ("compute.aws_lb.this", "compute.aws_ecs_service.app", "traffic", None),
    ("compute.aws_ecs_service.app", "database.aws_db_instance.this", "data", 5432),
    ("compute.aws_ecs_service.app", "monitoring.aws_cloudwatch_log_group.ecs", "logs", None),
    ("compute.aws_ecs_service.app", "iam.aws_iam_role.task_execution", "iam", None),
    ("compute.aws_ecs_service.app", "iam.aws_iam_role.task", "iam", None),
    ("database.aws_db_instance.this", "database.aws_kms_key.database", "encryption", None),
    ("database.aws_db_instance.this", "iam.aws_iam_role.rds_monitoring", "iam", None),
    (
        "monitoring.aws_cloudwatch_log_group.ecs",
        "monitoring.aws_kms_key.logs",
        "encryption",
        None,
    ),
    (
        "monitoring.aws_cloudwatch_log_group.flow_logs",
        "monitoring.aws_kms_key.logs",
        "encryption",
        None,
    ),
    (
        "iam.aws_iam_role.flow_logs",
        "monitoring.aws_cloudwatch_log_group.flow_logs",
        "iam",
        None,
    ),
)


class GraphError(ValueError):
    """The inventory or parameters cannot be turned into a graph."""


def _attributes(address: str, modules: Params, az_count: int) -> dict[str, Any]:
    """Attributes worth drawing or pricing, by "<module>.<address>"."""
    compute = modules["compute"]
    database = modules["database"]
    monitoring = modules["monitoring"]
    table: dict[str, Callable[[], dict[str, Any]]] = {
        "compute.aws_lb.this": lambda: {"scheme": "internet-facing"},
        "compute.aws_ecs_service.app": lambda: {
            "launch_type": "FARGATE",
            "task_size": compute["task_size"],
            "min_tasks": compute["min_tasks"],
            "max_tasks": compute["max_tasks"],
            "zones": az_count,
        },
        "database.aws_db_instance.this": lambda: {
            "engine": "postgres",
            "instance_class": database["instance_class"],
            "storage_gb": database["storage_gb"],
            "backup_retention_days": database["backup_retention_days"],
            "multi_az": az_count == 2,
        },
        "monitoring.aws_cloudwatch_log_group.ecs": lambda: {
            "retention_days": monitoring["log_retention_days"]
        },
        "monitoring.aws_cloudwatch_log_group.flow_logs": lambda: {
            "retention_days": monitoring["log_retention_days"]
        },
    }
    return table[address]() if address in table else {}


def _count(entry: Mapping[str, Any], modules: Params) -> tuple[int, str | None]:
    """How many instances the resource has, and the optional input name if it is optional."""
    instances = entry["instances"]
    if "fixed" in instances:
        return int(instances["fixed"]), None
    if "parameter" in instances:
        module, _, name = str(instances["parameter"]).partition(".")
        return int(modules[module][name]), None
    if "optional" in instances:
        return 1, str(instances["optional"])  # 0 or 1, decided when the project is deployed
    raise GraphError(f"{entry['address']}: unknown instances {instances!r}")


def expected_count(entry: Mapping[str, Any], modules: Params) -> tuple[int, str | None]:
    """How many instances an inventory entry has for these module inputs (public form of
    `_count`; the diagram's parity check compares the drawn count to it)."""
    return _count(entry, modules)


def _tf(module: str, address: str, index: int | None = None, total: int = 1) -> str:
    suffix = f"[{index}]" if index is not None and total > 1 else ""
    return f"module.{module}.{address}{suffix}"


def build_graph(
    inventory: Mapping[str, Any],
    parameters: Params,
    *,
    region: str,
    template_version: str,
) -> Graph:
    """Build the graph for one version. `parameters` must be complete and already validated."""
    modules = {module: dict(values) for module, values in parameters.items()}
    az_count = int(modules["network"]["az_count"])
    if az_count not in (1, 2):
        raise GraphError("network.az_count must be 1 or 2")

    groups: list[dict[str, Any]] = [
        {"id": "region", "kind": "region", "parent": None, "name": region},
    ]
    nodes: list[dict[str, Any]] = []
    hidden: list[dict[str, Any]] = []

    for layer in LAYERS:
        groups.append({"id": f"layer-{layer}", "kind": "layer", "parent": "region", "layer": layer})

    for index, suffix in enumerate(ZONE_SUFFIXES):
        groups.append(
            {
                "id": f"az-{suffix}",
                "kind": "az",
                "parent": "vpc",
                "name": f"{region}{suffix}",
                "active": index < az_count,
            }
        )

    for entry in inventory["resources"]:
        module, address = entry["module"], entry["address"]
        key = f"{module}.{address}"
        count, optional = _count(entry, modules)
        kind = entry["representation"]

        if kind == "hidden":
            item: dict[str, Any] = {"address": _tf(module, address), "type": entry["type"]}
            if optional:
                item["optional"] = optional
            else:
                item["count"] = count
            hidden.append(item)
        elif kind == "group":
            if entry["group"] == "vpc":
                groups.append(
                    {
                        "id": "vpc",
                        "kind": "vpc",
                        "parent": "region",
                        "tf_address": _tf(module, address),
                    }
                )
            elif entry["group"] == "subnet":
                tier = entry["tier"]
                for i in range(count):
                    suffix = ZONE_SUFFIXES[i]
                    groups.append(
                        {
                            "id": f"subnet-{tier}-{suffix}",
                            "kind": "subnet",
                            "tier": tier,
                            "parent": f"az-{suffix}",
                            "tf_address": _tf(module, address, i, count),
                        }
                    )
            else:
                raise GraphError(f"{key}: unknown group {entry['group']!r}")
        elif kind == "node":
            node_layer = LAYER_BY_ADDRESS.get(key)
            if node_layer is None:
                raise GraphError(f"{key}: no layer is defined for this resource")
            if optional or count != 1:
                raise GraphError(f"{key}: drawn resources must have exactly one instance")
            nodes.append(
                {
                    "id": key,
                    "type": entry["node"],
                    "layer": node_layer,
                    "group": _node_group(key, az_count),
                    "tf_address": _tf(module, address),
                    "attributes": _attributes(key, modules, az_count),
                    "pricing": sorted(p["hint"] for p in entry.get("pricing", [])),
                }
            )
        else:
            raise GraphError(f"{key}: unknown representation {kind!r}")

    node_ids = {n["id"] for n in nodes}
    edges: list[dict[str, Any]] = []
    for source, target, edge_kind, port in EDGES:
        if source not in node_ids or target not in node_ids:
            raise GraphError(f"edge {source} -> {target} names a resource that is not drawn")
        edge: dict[str, Any] = {"from": source, "to": target, "kind": edge_kind}
        if port is not None:
            edge["port"] = port
        edges.append(edge)

    return {
        "schema": SCHEMA,
        "template": inventory["template"],
        "template_version": template_version,
        "region": region,
        "groups": sorted(groups, key=lambda g: g["id"]),
        "nodes": sorted(nodes, key=lambda n: n["id"]),
        "edges": sorted(edges, key=lambda e: (e["from"], e["to"], e["kind"])),
        "hidden": sorted(hidden, key=lambda h: h["address"]),
        "modules": modules,
    }


def _node_group(key: str, az_count: int) -> str:
    """The structural container a node is drawn in."""
    if key == "database.aws_db_instance.this":
        return "subnet-data-a"  # the primary; a standby (az_count 2) shares this node
    if key == "compute.aws_ecs_service.app":
        return "subnet-public-a" if az_count == 1 else "vpc"
    if key.startswith(("network.", "compute.")):
        return "vpc"
    return "region"


# --- canonical serialization -------------------------------------------------------------


def _normalize(value: Any) -> Any:
    """Integral floats become ints, so 2.0 and 2 serialize the same. NaN and inf are refused."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise GraphError("graph values must be finite numbers")
        return int(value) if value.is_integer() else value
    if isinstance(value, Mapping):
        return {str(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    raise GraphError(f"graph values must be JSON values, got {type(value).__name__}")


def canonical_bytes(graph: Mapping[str, Any]) -> bytes:
    """The graph as canonical UTF-8 JSON: sorted keys, no spaces, one trailing newline.

    Arrays are already ordered by `build_graph` (by id, by edge endpoints, by address), so the
    bytes depend only on the graph's content.
    """
    text = json.dumps(_normalize(graph), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def graph_sha256(graph: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(graph)).hexdigest()
