"""The architecture graph (generation-pipeline tasks 2.1 to 2.3)."""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

import pytest

from app.graph import (
    EDGES,
    LAYER_BY_ADDRESS,
    LAYERS,
    SCHEMA,
    GraphError,
    build_graph,
    canonical_bytes,
    graph_sha256,
)
from tests.templates_support import (
    GOLDEN_DIR,
    fixture_names,
    full_parameters,
    load_fixture,
    load_inventory,
)

NAMES = fixture_names()


def graph_for(name: str) -> dict[str, Any]:
    fixture = load_fixture(name)
    return build_graph(
        load_inventory(),
        full_parameters(fixture),
        region=fixture["region"],
        template_version="1.0.0",
    )


def expected_addresses() -> set[str]:
    """Every Terraform address the inventory says the template creates, with [i] for counts."""
    out: set[str] = set()
    for entry in load_inventory()["resources"]:
        base = f"module.{entry['module']}.{entry['address']}"
        inst = entry["instances"]
        count = inst.get("fixed", 1)
        if "parameter" in inst:
            raise AssertionError("1.0.0 has no parameter-counted resources")
        if count > 1:
            out.update(f"{base}[{i}]" for i in range(count))
        else:
            out.add(base)
    return out


def graph_addresses(graph: dict[str, Any]) -> list[str]:
    """Addresses the graph accounts for: nodes, groups with a resource, and hidden."""
    out = [n["tf_address"] for n in graph["nodes"]]
    out += [g["tf_address"] for g in graph["groups"] if "tf_address" in g]
    for h in graph["hidden"]:
        count = h.get("count", 1)
        out += [h["address"]] if count == 1 else [f"{h['address']}[{i}]" for i in range(count)]
    return out


# --- 2.3: every resource once, no extras ---


@pytest.mark.parametrize("name", NAMES)
def test_every_resource_appears_exactly_once_and_nothing_extra(name: str) -> None:
    addresses = graph_addresses(graph_for(name))
    assert len(addresses) == len(set(addresses)), "an address appears twice"
    assert set(addresses) == expected_addresses()


@pytest.mark.parametrize("name", NAMES)
def test_every_node_maps_to_one_address_and_has_a_known_layer(name: str) -> None:
    graph = graph_for(name)
    assert graph["schema"] == SCHEMA
    ids = [n["id"] for n in graph["nodes"]]
    assert len(ids) == len(set(ids))
    for node in graph["nodes"]:
        assert node["tf_address"].startswith("module.")
        assert "[" not in node["tf_address"]  # a drawn node is one resource
        assert node["layer"] in LAYERS
        assert node["group"] in {g["id"] for g in graph["groups"]}
    assert {n["layer"] for n in graph["nodes"]} == set(LAYERS)


def test_every_drawn_resource_in_the_inventory_has_a_layer() -> None:
    drawn = {
        f"{e['module']}.{e['address']}"
        for e in load_inventory()["resources"]
        if e["representation"] == "node"
    }
    assert drawn == set(LAYER_BY_ADDRESS)


@pytest.mark.parametrize("name", NAMES)
def test_edges_join_existing_nodes_and_are_not_duplicated(name: str) -> None:
    graph = graph_for(name)
    ids = {n["id"] for n in graph["nodes"]}
    keys = [(e["from"], e["to"], e["kind"]) for e in graph["edges"]]
    assert len(keys) == len(set(keys)) == len(EDGES)
    for source, target, _ in keys:
        assert source in ids
        assert target in ids


@pytest.mark.parametrize("name", NAMES)
def test_groups_form_a_tree_under_the_region(name: str) -> None:
    graph = graph_for(name)
    by_id = {g["id"]: g for g in graph["groups"]}
    assert len(by_id) == len(graph["groups"])
    roots = [g for g in graph["groups"] if g["parent"] is None]
    assert [g["id"] for g in roots] == ["region"]
    for group in graph["groups"]:
        node, seen = group, set()
        while node["parent"] is not None:
            assert node["id"] not in seen, "cycle"
            seen.add(node["id"])
            node = by_id[node["parent"]]
        assert node["id"] == "region"
    kinds = {g["kind"] for g in graph["groups"]}
    assert kinds == {"region", "vpc", "az", "subnet", "layer"}
    subnets = [g["id"] for g in graph["groups"] if g["kind"] == "subnet"]
    assert subnets == [
        "subnet-data-a",
        "subnet-data-b",
        "subnet-public-a",
        "subnet-public-b",
    ]  # always two zones, matching the template


def test_no_nat_gateway_and_no_enterprise_services() -> None:
    types = {n["type"] for n in graph_for("az2")["nodes"]}
    assert types == {
        "internet_gateway",
        "load_balancer",
        "ecs_service",
        "rds_instance",
        "log_group",
        "kms_key",
        "iam_role",
    }


# --- az_count variants ---


def _az_states(graph: dict[str, Any]) -> dict[str, bool]:
    return {g["id"]: g["active"] for g in graph["groups"] if g["kind"] == "az"}


def _node_of(graph: dict[str, Any], node_type: str) -> dict[str, Any]:
    return next(n for n in graph["nodes"] if n["type"] == node_type)


def test_one_zone_and_two_zone_variants() -> None:
    one, two = graph_for("az1"), graph_for("az2")
    assert _az_states(one) == {"az-a": True, "az-b": False}
    assert _az_states(two) == {"az-a": True, "az-b": True}

    assert _node_of(one, "rds_instance")["attributes"]["multi_az"] is False
    assert _node_of(two, "rds_instance")["attributes"]["multi_az"] is True  # one node, a standby
    assert _node_of(one, "ecs_service")["group"] == "subnet-public-a"
    assert _node_of(two, "ecs_service")["group"] == "vpc"
    # Same resources in both: only attributes and placement differ.
    assert [n["id"] for n in one["nodes"]] == [n["id"] for n in two["nodes"]]
    assert graph_addresses(one) == graph_addresses(two)


def test_az_count_outside_one_or_two_is_refused() -> None:
    params = full_parameters(load_fixture("az1"))
    params["network"]["az_count"] = 3
    with pytest.raises(GraphError, match="az_count"):
        build_graph(load_inventory(), params, region="us-east-1", template_version="1.0.0")


def test_parameters_reach_node_attributes_and_module_inputs() -> None:
    graph = graph_for("maximum")
    attrs = {n["id"]: n["attributes"] for n in graph["nodes"]}
    assert attrs["compute.aws_ecs_service.app"]["task_size"] == "2vcpu-4gb"
    assert attrs["compute.aws_ecs_service.app"]["max_tasks"] == 20
    assert attrs["database.aws_db_instance.this"]["storage_gb"] == 1000
    assert attrs["monitoring.aws_cloudwatch_log_group.ecs"]["retention_days"] == 365
    assert graph["modules"] == full_parameters(load_fixture("maximum"))
    assert graph["region"] == "eu-west-1"


def test_pricing_hints_travel_with_the_nodes() -> None:
    nodes = {n["id"]: n for n in graph_for("default")["nodes"]}
    assert nodes["compute.aws_lb.this"]["pricing"] == [
        "alb_hours",
        "alb_lcu_hours",
        "data_transfer_out_gb",
    ]
    assert nodes["network.aws_internet_gateway.this"]["pricing"] == []


def test_optional_resource_is_listed_as_optional_not_counted() -> None:
    hidden = {h["address"]: h for h in graph_for("default")["hidden"]}
    https = hidden["module.compute.aws_lb_listener.https"]
    assert https["optional"] == "certificate_arn"
    assert "count" not in https
    assert hidden["module.network.aws_route_table_association.public"]["count"] == 2


# --- determinism ---


@pytest.mark.parametrize("name", NAMES)
def test_identical_bytes_across_runs(name: str) -> None:
    first = canonical_bytes(graph_for(name))
    for _ in range(3):
        assert canonical_bytes(graph_for(name)) == first
    assert graph_sha256(graph_for(name)) == graph_sha256(graph_for(name))


def test_bytes_do_not_depend_on_input_order() -> None:
    fixture = load_fixture("az2")
    params = full_parameters(fixture)
    reordered = {m: dict(reversed(list(v.items()))) for m, v in reversed(list(params.items()))}
    inventory = load_inventory()
    shuffled = copy.deepcopy(inventory)
    shuffled["resources"] = list(reversed(shuffled["resources"]))
    a = build_graph(inventory, params, region=fixture["region"], template_version="1.0.0")
    b = build_graph(shuffled, reordered, region=fixture["region"], template_version="1.0.0")
    assert canonical_bytes(a) == canonical_bytes(b)


def test_canonical_form() -> None:
    raw = canonical_bytes(graph_for("default"))
    text = raw.decode("utf-8")
    assert text.endswith("}\n")
    assert text.count("\n") == 1  # one line, one trailing newline
    assert "\r" not in text
    assert ": " not in text.replace('": "', "")  # no padding spaces
    assert json.loads(text)["schema"] == SCHEMA
    # Keys are sorted at every level.
    assert text.index('"edges"') < text.index('"groups"') < text.index('"hidden"')


def test_integral_floats_serialize_as_integers_and_bad_numbers_are_refused() -> None:
    assert canonical_bytes({"a": 2.0, "b": 2.5}) == b'{"a":2,"b":2.5}\n'
    with pytest.raises(GraphError):
        canonical_bytes({"a": float("nan")})
    with pytest.raises(GraphError):
        canonical_bytes({"a": object()})


def test_no_timestamps_names_or_account_ids() -> None:
    for name in NAMES:
        text = canonical_bytes(graph_for(name)).decode()
        assert not re.search(r"\b\d{12}\b", text), "an AWS account id"
        assert not re.search(r"\d{4}-\d{2}-\d{2}", text), "a date"
        fixture = load_fixture(name)
        assert fixture["project_name"] not in text
        assert fixture["customer_name"] not in text
        assert fixture["name_prefix"] not in text


def test_a_drawn_resource_without_a_layer_is_an_error() -> None:
    inventory = load_inventory()
    inventory["resources"].append(
        {
            "module": "compute",
            "address": "aws_lb.extra",
            "type": "aws_lb",
            "representation": "node",
            "node": "load_balancer",
            "instances": {"fixed": 1},
            "pricing": [],
        }
    )
    params = full_parameters(load_fixture("default"))
    with pytest.raises(GraphError, match="no layer"):
        build_graph(inventory, params, region="us-east-1", template_version="1.0.0")


# --- golden graphs ---


@pytest.mark.parametrize("name", NAMES)
def test_graph_matches_the_stored_golden_file(name: str) -> None:
    path = GOLDEN_DIR / f"{name}.graph.json"
    actual = canonical_bytes(graph_for(name))
    if os.environ.get("UPDATE_GOLDEN") == "1":
        path.write_bytes(actual)
    assert path.exists(), "run: UPDATE_GOLDEN=1 uv run pytest tests/test_graph.py, then review"
    assert path.read_bytes() == actual, (
        "graph changed; if intended, run UPDATE_GOLDEN=1 uv run pytest tests/test_graph.py "
        "and review the diff"
    )
