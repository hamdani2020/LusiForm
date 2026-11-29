"""The diagram: layout, writers, validation and the parity check."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from lusiform_common.messages import (
    DiagramFailed,
    DiagramJob,
    DiagramStarted,
    DiagramSucceeded,
    artifact_prefix,
    diagram_keys,
)

from app.diagram import icons, parity, validate
from app.diagram.build import build_diagram
from app.diagram.drawio import write_drawio
from app.diagram.handler import DiagramHandler
from app.diagram.layout import GRID, compute_layout
from app.generation import GenerationHandler
from app.graph import build_graph, canonical_bytes, graph_sha256
from app.jobs import Job, LeaveOnQueue, RetryLater
from app.render import name_prefix_for, render_project
from tests.templates_support import (
    TEMPLATES_ROOT,
    VERSION_DIR,
    fixture_names,
    full_parameters,
    load_fixture,
    load_inventory,
)
from tests.test_generation import FakeResults, make_job, settings
from tests.test_generation import envelope as generate_envelope
from tests.test_validation import RESULTS_URL, Store, client_error

GOLDEN = Path(__file__).parent / "golden" / "diagram"
SECRET_NOTE = "SECRET-NOTE-do-not-leak"
ICONS = icons.load()


def project(name: str) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any]]:
    data = load_fixture(name)
    inventory = load_inventory()
    graph = build_graph(
        inventory, full_parameters(data), region=data["region"], template_version="1.0.0"
    )
    files = render_project(
        graph,
        VERSION_DIR,
        name_prefix=name_prefix_for(uuid.UUID(int=1)),
        project_name=data["project_name"],
        customer_name=data["customer_name"],
    )
    return graph, files, inventory


def layout_of(name: str) -> Any:
    graph, _, _ = project(name)
    return compute_layout(graph, ICONS.type_labels())


def layout_json(name: str) -> str:
    lay = layout_of(name)
    doc = {
        "size": [lay.width, lay.height],
        "groups": {g.id: [g.box.x, g.box.y, g.box.w, g.box.h] for g in lay.groups},
        "nodes": {n.id: [n.box.x, n.box.y, n.box.w, n.box.h] for n in lay.nodes},
        "edges": {e.id: [list(p) for p in e.points] for e in lay.edges},
    }
    return json.dumps(doc, sort_keys=True, indent=1) + "\n"


# --- layout ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", fixture_names())
def test_the_layout_matches_its_golden_file(name: str) -> None:
    golden = GOLDEN / f"{name}.layout.json"
    if os.environ.get("UPDATE_DIAGRAM_GOLDEN"):
        golden.write_text(layout_json(name))
    assert golden.read_text() == layout_json(name)


@pytest.mark.parametrize("name", fixture_names())
def test_every_coordinate_and_size_is_an_integer_on_the_grid(name: str) -> None:
    lay = layout_of(name)
    boxes = [g.box for g in lay.groups] + [n.box for n in lay.nodes]
    for b in boxes:
        assert all(isinstance(v, int) and v % GRID == 0 for v in (b.x, b.y, b.w, b.h)), b
    for edge in lay.edges:
        for x, y in edge.points:
            assert isinstance(x, int) and isinstance(y, int)
            assert x % GRID == 0 and y % GRID == 0, edge.id


@pytest.mark.parametrize("name", fixture_names())
def test_every_node_is_inside_its_group_and_every_group_inside_its_parent(name: str) -> None:
    lay = layout_of(name)
    for node in lay.nodes:
        assert lay.group(node.group).box.contains(node.box), node.id
    for group in lay.groups:
        if group.parent:
            assert lay.group(group.parent).box.contains(group.box), group.id
    assert lay.group("region").box.w == lay.width


@pytest.mark.parametrize("name", fixture_names())
def test_siblings_never_overlap(name: str) -> None:
    lay = layout_of(name)

    def overlap(a: Any, b: Any) -> bool:
        return not (a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y)

    nodes = lay.nodes
    for i, a in enumerate(nodes):
        for b in nodes[i + 1 :]:
            assert not overlap(a.box, b.box), (a.id, b.id)
    siblings: dict[str | None, list[Any]] = {}
    for g in lay.groups:
        siblings.setdefault(g.parent, []).append(g)
    for group_list in siblings.values():
        for i, a in enumerate(group_list):
            for b in group_list[i + 1 :]:
                assert not overlap(a.box, b.box), (a.id, b.id)


def test_one_zone_still_shows_both_columns_but_only_the_first_holds_the_workload() -> None:
    lay = layout_of("az1")
    ids = {g.id for g in lay.groups}
    assert {"az-a", "az-b", "subnet-public-b", "subnet-data-b"} <= ids
    in_b = [n.id for n in lay.nodes if n.group.endswith("-b")]
    assert in_b == []
    ecs = next(n for n in lay.nodes if n.type == "ecs_service")
    assert ecs.group == "subnet-public-a"
    assert lay.group("az-b").label.endswith("(not used by the workload)")


def test_two_zones_draw_the_service_across_both_at_the_vpc_level() -> None:
    lay = layout_of("az2")
    ecs = next(n for n in lay.nodes if n.type == "ecs_service")
    assert ecs.group == "vpc"
    assert not any(g.label.endswith("(not used by the workload)") for g in lay.groups)
    a, b = lay.group("az-a").box, lay.group("az-b").box
    assert a.x < b.x and a.y == b.y  # columns left to right in name order


def test_zones_are_columns_with_the_subnet_tiers_in_a_fixed_order() -> None:
    lay = layout_of("az2")
    for az in ("a", "b"):
        public, data = lay.group(f"subnet-public-{az}").box, lay.group(f"subnet-data-{az}").box
        assert public.y < data.y and public.x == data.x
    assert lay.group("subnet-public-a").box.y == lay.group("subnet-public-b").box.y


def test_the_same_graph_always_gives_the_same_layout() -> None:
    assert layout_json("az2") == layout_json("az2")


# --- writers ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", fixture_names())
def test_both_files_are_byte_identical_across_runs(name: str) -> None:
    first = build_diagram(*_args(name))
    second = build_diagram(*_args(name))
    assert first.drawio == second.drawio
    assert first.svg == second.svg


def _args(name: str) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any]]:
    return project(name)


def test_a_different_graph_gives_a_different_diagram() -> None:
    assert build_diagram(*project("az1")).drawio != build_diagram(*project("az2")).drawio


@pytest.mark.parametrize("name", fixture_names())
def test_the_files_hold_no_timestamp_host_account_or_note(name: str) -> None:
    data = load_fixture(name)
    graph, files, inventory = project(name)
    out = build_diagram(graph, files, inventory)
    for blob in (out.drawio, out.svg):
        text = blob.decode()
        assert not re.search(r"\b\d{12}\b", text), "an AWS account id"
        assert not re.search(r"\b20\d\d-\d\d-\d\dT", text), "a timestamp"
        assert not re.search(r"\b(modified|agent|host|etag|version)=", text)
        assert SECRET_NOTE not in text
        assert data["customer_name"] not in text and data["project_name"] not in text
        assert not re.search(r"AKIA[0-9A-Z]{16}|password|secret", text, re.I)


@pytest.mark.parametrize("name", fixture_names())
def test_the_svg_is_inert_and_selectable(name: str) -> None:
    graph, files, inventory = project(name)
    text = build_diagram(graph, files, inventory).svg.decode()
    assert "<script" not in text and "<foreignObject" not in text and "<style" not in text
    assert not re.search(r"\son[a-z]+=", text)
    assert "href=" not in text and "xlink" not in text and "@import" not in text
    assert text.count("http") == 1 and 'xmlns="http://www.w3.org/2000/svg"' in text
    for node in graph["nodes"]:
        pattern = f'data-node-id="{node["id"]}" data-layer="{node["layer"]}"'
        assert pattern in text, node["id"]
    assert len(re.findall(r"data-edge-id=", text)) == len(graph["edges"])
    assert 'fill="url(' not in text and "url(#arrow)" in text


def test_every_drawn_node_type_is_in_the_approved_icon_set() -> None:
    for name in fixture_names():
        graph, _, _ = project(name)
        for node in graph["nodes"]:
            assert node["type"] in ICONS.nodes, node["type"]
    assert set(ICONS.nodes) >= {"internet_gateway", "load_balancer", "ecs_service", "rds_instance"}


def test_the_drawio_file_carries_the_attributes_parity_reads() -> None:
    graph, files, inventory = project("az2")
    parsed = validate.parse(build_diagram(graph, files, inventory).drawio)
    nodes = {c.attrs["lusiform_node_id"]: c for c in parsed.cells if "lusiform_node_id" in c.attrs}
    assert set(nodes) == {n["id"] for n in graph["nodes"]}
    for node in graph["nodes"]:
        cell = nodes[node["id"]]
        assert cell.id == f"node:{node['id']}"
        assert cell.attrs["tf_address"] == node["tf_address"]
        assert cell.attrs["layer"] == node["layer"]
    edge_ids = {c.id for c in parsed.cells if c.edge}
    assert edge_ids == {f"edge:{e['from']}:{e['to']}:{e['kind']}" for e in graph["edges"]}


def test_the_drawio_file_is_uncompressed_and_has_no_build_details() -> None:
    graph, files, inventory = project("az2")
    text = build_diagram(graph, files, inventory).drawio.decode()
    assert text.startswith('<mxfile compressed="false">')
    assert "<mxGraphModel" in text and "<root>" in text


# --- validation ------------------------------------------------------------------------------


def good_drawio(name: str = "az2") -> bytes:
    return build_diagram(*project(name)).drawio


@pytest.mark.parametrize("name", fixture_names())
def test_the_template_fixtures_pass_validation(name: str) -> None:
    parsed = validate.parse(good_drawio(name))
    assert parsed.problems == [] and parsed.dangling_edges == []
    assert parsed.cells


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t[: len(t) // 2],
        lambda t: t.replace("</root>", ""),
        lambda t: "not xml at all",
        lambda t: "",
    ],
)
def test_a_file_that_is_not_well_formed_fails(mutate: Any) -> None:
    parsed = validate.parse(mutate(good_drawio().decode()).encode())
    assert parsed.problems and parsed.cells == []


def test_an_edge_to_a_missing_shape_is_dangling() -> None:
    text = good_drawio().decode()
    text = text.replace('target="node:compute.aws_lb.this"', 'target="node:does.not.exist"', 1)
    parsed = validate.parse(text.encode())
    assert len(parsed.dangling_edges) == 1
    assert any("does not connect two existing shapes" in p for p in parsed.problems)


def test_an_edge_to_a_group_is_caught_by_parity_as_dangling() -> None:
    graph, files, inventory = project("az2")
    text = (
        good_drawio().decode().replace('target="node:compute.aws_lb.this"', 'target="group:vpc"', 1)
    )
    found = parity_for(graph, files, inventory, text.encode())
    assert [m.type for m in found if m.subject.startswith("edge:")] == ["dangling_edge"]


def test_an_unapproved_shape_fails() -> None:
    text = good_drawio().decode().replace("mxgraph.aws4.fargate", "mxgraph.aws4.something_else")
    parsed = validate.parse(text.encode())
    assert any("not in the approved icon set" in p for p in parsed.problems)


def test_a_shape_with_no_style_fails() -> None:
    text = (
        good_drawio()
        .decode()
        .replace('style="shape=mxgraph.aws4.internet_gateway;', 'style="rounded=1;', 1)
    )
    assert any("approved icon set" in p for p in validate.parse(text.encode()).problems)


def test_a_duplicate_id_and_a_missing_parent_fail() -> None:
    text = good_drawio().decode()
    dup = text.replace(
        'id="node:compute.aws_lb.this"', 'id="node:network.aws_internet_gateway.this"', 1
    )
    assert any("share the same id" in p for p in validate.parse(dup.encode()).problems)
    orphan = text.replace('parent="group:vpc"', 'parent="group:nowhere"', 1)
    assert any("no valid parent" in p for p in validate.parse(orphan.encode()).problems)


def test_entity_expansion_is_rejected_not_expanded() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
        '<mxfile><diagram><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0" '
        'value="&c;"/></root></mxGraphModel></diagram></mxfile>'
    )
    started = time.monotonic()
    parsed = validate.parse(bomb.encode())
    assert parsed.problems and parsed.cells == []
    assert time.monotonic() - started < 2


def test_an_external_entity_is_rejected() -> None:
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        '<mxfile><diagram><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0" '
        'value="&e;"/></root></mxGraphModel></diagram></mxfile>'
    )
    parsed = validate.parse(xxe.encode())
    assert parsed.problems and "root:" not in repr(parsed)


def test_a_compressed_diagram_is_not_accepted() -> None:
    parsed = validate.parse(b"<mxfile><diagram>eJzLSM3JyQcABiwCFQ==</diagram></mxfile>")
    assert parsed.problems


# --- parity ----------------------------------------------------------------------------------


def parity_for(
    graph: dict[str, Any],
    files: dict[str, bytes],
    inventory: dict[str, Any],
    drawio: bytes | None = None,
) -> list[Any]:
    parsed = validate.parse(drawio or write_drawio(compute_layout(graph, ICONS.type_labels())))
    return parity.check_parity(
        view=parity.read_diagram(parsed.cells),
        terraform=parity.parse_terraform(files),
        graph=graph,
        inventory=inventory,
        dangling_edges=parsed.dangling_edges,
    )


@pytest.mark.parametrize("name", fixture_names())
def test_every_template_fixture_has_zero_mismatches(name: str) -> None:
    graph, files, inventory = project(name)
    assert parity_for(graph, files, inventory) == []
    out = build_diagram(graph, files, inventory)
    assert out.parity == "passed" and out.validation == "passed"


def test_the_parsed_terraform_finds_the_blocks_and_the_cross_module_references() -> None:
    _, files, _ = project("az2")
    model = parity.parse_terraform(files)
    assert "module.compute.aws_lb.this" in model.blocks
    assert "module.network.aws_subnet.public" in model.blocks
    # The service reaches the database through the task definition and the root module's wiring.
    assert (
        "module.database.aws_db_instance.this"
        in model.links["module.compute.aws_ecs_task_definition.app"]
    )
    assert (
        "module.monitoring.aws_kms_key.logs"
        in model.links["module.monitoring.aws_cloudwatch_log_group.ecs"]
    )


def types(found: list[Any]) -> set[str]:
    return {m.type for m in found}


def test_missing_in_diagram_when_a_block_is_neither_drawn_nor_hidden() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    graph["hidden"] = [
        h for h in graph["hidden"] if h["address"] != "module.compute.aws_lb_listener.http"
    ]
    found = parity_for(graph, files, inventory)
    assert [m.subject for m in found if m.type == "missing_in_diagram"] == [
        "module.compute.aws_lb_listener.http"
    ]
    assert found[0].where == "terraform (module compute)"


def test_missing_in_diagram_when_the_terraform_has_a_resource_the_graph_does_not_know() -> None:
    graph, files, inventory = project("az2")
    files = dict(files)
    files["modules/monitoring/main.tf"] += (
        b'\nresource "aws_sns_topic" "extra" {\n  name = "x"\n}\n'
    )
    found = parity_for(graph, files, inventory)
    assert ("missing_in_diagram", "module.monitoring.aws_sns_topic.extra") in {
        (m.type, m.subject) for m in found
    }


def test_extra_in_diagram_when_a_drawn_resource_has_no_terraform_block() -> None:
    graph, files, inventory = project("az2")
    drawio = (
        good_drawio("az2")
        .decode()
        .replace(
            'tf_address="module.compute.aws_lb.this"', 'tf_address="module.compute.aws_lb.ghost"'
        )
    )
    found = parity_for(graph, files, inventory, drawio.encode())
    kinds = {(m.type, m.subject) for m in found}
    assert ("extra_in_diagram", "module.compute.aws_lb.ghost") in kinds
    assert ("missing_in_diagram", "module.compute.aws_lb.this") in kinds


def test_count_mismatch_when_a_resource_is_drawn_the_wrong_number_of_times() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    graph["groups"] = [g for g in graph["groups"] if g["id"] != "subnet-public-b"]
    found = parity_for(graph, files, inventory)
    assert [m.subject for m in found if m.type == "count_mismatch"] == [
        "module.network.aws_subnet.public: 1 drawn or listed, 2 expected"
    ]


def test_count_mismatch_for_a_hidden_resource_listed_with_the_wrong_count() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    for h in graph["hidden"]:
        if h["address"] == "module.network.aws_route_table_association.public":
            h["count"] = 1
    found = parity_for(graph, files, inventory)
    assert "count_mismatch" in types(found)


def test_a_count_that_follows_the_parameters_is_expected_not_mismatched() -> None:
    # az_count 1 and 2 both pass: the expected number is evaluated from the parameters.
    for name in ("az1", "az2"):
        assert parity_for(*project(name)) == []


def test_edge_without_reference_when_two_drawn_resources_are_not_connected_in_terraform() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    graph["edges"].append(
        {
            "from": "iam.aws_iam_role.flow_logs",
            "to": "network.aws_internet_gateway.this",
            "kind": "traffic",
        }
    )
    found = parity_for(graph, files, inventory)
    assert [m.subject for m in found if m.type == "edge_without_reference"] == [
        "module.iam.aws_iam_role.flow_logs -> module.network.aws_internet_gateway.this"
    ]


def test_an_edge_is_not_supported_just_because_both_ends_reference_the_vpc() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    # The load balancer and the database both reference the VPC, but not each other.
    graph["edges"].append(
        {"from": "compute.aws_lb.this", "to": "database.aws_kms_key.database", "kind": "traffic"}
    )
    assert "edge_without_reference" in types(parity_for(graph, files, inventory))


def test_dangling_edge_is_reported_as_a_parity_failure() -> None:
    graph, files, inventory = project("az2")
    drawio = (
        good_drawio("az2")
        .decode()
        .replace('target="node:compute.aws_lb.this"', 'target="node:nothing"', 1)
    )
    found = parity_for(graph, files, inventory, drawio.encode())
    assert "dangling_edge" in types(found)


def test_parity_passes_only_with_no_mismatch_of_any_type() -> None:
    graph, files, inventory = project("az2")
    bad = copy.deepcopy(graph)
    bad["hidden"] = bad["hidden"][1:]
    out = build_diagram(bad, files, inventory)
    assert out.parity == "failed" and out.mismatches


def test_each_mismatch_names_its_type_subject_and_place() -> None:
    graph, files, inventory = project("az2")
    graph = copy.deepcopy(graph)
    graph["hidden"] = graph["hidden"][1:]
    for m in parity_for(graph, files, inventory):
        assert m.type and m.subject and m.where


def test_a_diagram_job_for_a_standard_project_takes_well_under_ten_seconds() -> None:
    graph, files, inventory = project("maximum")
    started = time.monotonic()
    build_diagram(graph, files, inventory)
    assert time.monotonic() - started < 10


# --- the job ---------------------------------------------------------------------------------


def diagram_job(store: Store, fixture: str = "az2", note: bool = False) -> DiagramJob:
    generate = make_job(fixture)
    if note:
        generate = generate.model_copy(
            update={"display": generate.display.model_copy(update={"project_name": SECRET_NOTE})}
        )
    GenerationHandler(settings(), store, FakeResults(), RESULTS_URL)(generate_envelope(generate))
    prefix = artifact_prefix(generate.partner_id, generate.project_id, generate.version_number)
    manifest = store.objects[f"{prefix}manifest.json"]
    graph = json.loads(store.objects[f"{prefix}graph.json"])
    return DiagramJob(
        job_id=uuid.uuid4(),
        partner_id=generate.partner_id,
        project_id=generate.project_id,
        version_id=generate.version_id,
        version_number=generate.version_number,
        template="startup",
        template_version="1.0.0",
        manifest_sha256=hashlib.sha256(manifest).hexdigest(),
        graph_sha256=graph_sha256(graph),
    )


def envelope(job: DiagramJob, receive_count: int = 1) -> Job:
    return Job(
        type="diagram",
        job_id=job.job_id,
        payload=json.loads(job.model_dump_json()),
        receive_count=receive_count,
    )


def run(store: Store, job: DiagramJob, **overrides: Any) -> tuple[Any, ...]:
    out = FakeResults()
    DiagramHandler(settings(**overrides), store, out, RESULTS_URL)(envelope(job))
    return tuple(out.messages())


def test_the_job_writes_both_files_and_reports_the_checks() -> None:
    store = Store()
    job = diagram_job(store)
    started, done = run(store, job)
    assert isinstance(started, DiagramStarted) and isinstance(done, DiagramSucceeded)
    drawio_key, svg_key = diagram_keys(job.partner_id, job.project_id, job.version_number)
    assert (done.drawio.key, done.svg.key) == (drawio_key, svg_key)
    assert hashlib.sha256(store.objects[drawio_key]).hexdigest() == done.drawio.sha256
    assert hashlib.sha256(store.objects[svg_key]).hexdigest() == done.svg.sha256
    assert (done.validation, done.parity) == ("passed", "passed")
    assert done.mismatches == [] and done.node_count == 12
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    assert drawio_key.startswith(prefix) and svg_key.startswith(prefix)


def test_two_jobs_for_the_same_version_write_identical_files() -> None:
    store = Store()
    job = diagram_job(store)
    run(store, job)
    keys = diagram_keys(job.partner_id, job.project_id, job.version_number)
    first = [store.objects[k] for k in keys]
    run(store, job.model_copy(update={"job_id": uuid.uuid4()}))
    assert [store.objects[k] for k in keys] == first


def test_no_intake_text_reaches_the_diagram_files() -> None:
    store = Store()
    job = diagram_job(store, note=True)
    run(store, job)
    for key in diagram_keys(job.partner_id, job.project_id, job.version_number):
        assert SECRET_NOTE.encode() not in store.objects[key]


def test_a_tampered_project_file_stops_the_job() -> None:
    store = Store()
    job = diagram_job(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    store.objects[f"{prefix}terraform/modules/compute/main.tf"] += b"\n# x\n"
    *_, failed = run(store, job)
    assert isinstance(failed, DiagramFailed) and failed.code == "files_modified"
    assert not any("diagram/" in k for k in store.objects)


def test_a_graph_that_differs_from_its_recorded_hash_stops_the_job() -> None:
    store = Store()
    job = diagram_job(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    graph = json.loads(store.objects[f"{prefix}graph.json"])
    graph["nodes"].pop()
    store.objects[f"{prefix}graph.json"] = canonical_bytes(graph)
    *_, failed = run(store, job)
    assert isinstance(failed, DiagramFailed) and failed.code == "graph_mismatch"


def test_a_manifest_that_differs_from_its_recorded_hash_stops_the_job() -> None:
    store = Store()
    job = diagram_job(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    store.objects[f"{prefix}manifest.json"] += b" "
    *_, failed = run(store, job)
    assert isinstance(failed, DiagramFailed) and failed.code == "manifest_mismatch"


def test_the_job_message_has_no_field_for_diagram_xml_or_layout() -> None:
    fields = set(DiagramJob.model_fields)
    assert not fields & {"xml", "drawio", "svg", "layout", "positions", "nodes", "edges", "graph"}
    with pytest.raises(Exception):  # noqa: B017 - pydantic's ValidationError
        DiagramJob.model_validate(
            {**json.loads(diagram_job(Store()).model_dump_json()), "xml": "<x/>"}
        )


def test_a_malformed_payload_is_reported() -> None:
    out = FakeResults()
    DiagramHandler(settings(), Store(), out, RESULTS_URL)(
        Job(type="diagram", job_id=uuid.uuid4(), payload={"nope": 1}, receive_count=1)
    )
    failed = out.messages()[-1]
    assert isinstance(failed, DiagramFailed) and failed.code == "invalid_job"


def test_storage_throttling_is_retried_then_given_up_on_the_last_attempt() -> None:
    store = Store()
    job = diagram_job(store)
    store.get_failures = [client_error("SlowDown", 503)]
    out = FakeResults()
    handler = DiagramHandler(settings(), store, out, RESULTS_URL)
    with pytest.raises(RetryLater):
        handler(envelope(job, receive_count=1))
    store.get_failures = [client_error("SlowDown", 503)]
    with pytest.raises(LeaveOnQueue):
        handler(envelope(job, receive_count=3))
    assert isinstance(out.messages()[-1], DiagramFailed)
    assert out.messages()[-1].code == "storage_unavailable"


def test_the_template_is_found_where_the_generator_found_it() -> None:
    assert (TEMPLATES_ROOT / "startup" / "1.0.0" / "inventory.json").exists()


# --- the official AWS icons ------------------------------------------------------------------

ASSETS = Path(__file__).resolve().parents[1] / "app" / "diagram" / "assets" / "aws"


def test_the_bundled_aws_icons_are_exactly_the_files_that_were_downloaded() -> None:
    manifest = json.loads((ASSETS / "manifest.json").read_text())
    on_disk = {p.name for p in ASSETS.glob("*.svg")}
    assert on_disk == set(manifest["files"])
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((ASSETS / name).read_bytes()).hexdigest() == digest, name


def test_the_notice_names_the_source_and_the_trademark() -> None:
    notice = (ASSETS / "NOTICE.md").read_text()
    assert "https://aws.amazon.com/architecture/icons/" in notice
    assert "trademarks of Amazon.com" in notice and "unmodified" in notice


def test_every_icon_the_icon_set_names_is_bundled() -> None:
    for icon in ICONS.nodes.values():
        assert (ASSETS / icon.asset).exists(), icon.asset
    for group in ICONS.groups.values():
        if group.asset:
            assert (ASSETS / group.asset).exists(), group.asset


def test_the_svg_embeds_each_icon_as_published_not_a_redrawn_stand_in() -> None:
    graph, files, inventory = project("az2")
    text = build_diagram(graph, files, inventory).svg.decode()
    for node in graph["nodes"]:
        _, inner = icons.asset_markup(ICONS.nodes[node["type"]].asset)
        assert inner in text, node["type"]  # the artwork, byte for byte, inside the drawing
    for group in ("region", "vpc", "subnet_public", "subnet_private"):
        _, inner = icons.asset_markup(ICONS.groups[group].asset or "")
        assert inner in text, group
    for node in graph["nodes"]:
        size, _ = icons.asset_markup(ICONS.nodes[node["type"]].asset)
        assert f'viewBox="0 0 {size} {size}"' in text


def test_embedding_drops_only_the_wrapper_not_the_artwork() -> None:
    raw = (ASSETS / "Arch_AWS-Fargate_48.svg").read_text()
    size, inner = icons.asset_markup("Arch_AWS-Fargate_48.svg")
    assert size == 64  # service icons are drawn on a 64-unit grid, resource icons on 48
    for path in re.findall(r' d="([^"]+)"', raw):
        assert path in inner
    assert "<title" not in inner and " id=" not in inner and "<?xml" not in inner


def test_the_same_icon_used_twice_leaves_no_duplicate_ids() -> None:
    graph, files, inventory = project("az2")
    text = build_diagram(graph, files, inventory).svg.decode()
    ids = re.findall(r'\sid="([^"]+)"', text)
    assert len(ids) == len(set(ids))


def test_edges_stay_out_of_the_nodes_they_do_not_join() -> None:
    lay = layout_of("az2")
    boxes = {n.id: n.box for n in lay.nodes}
    for edge in lay.edges:
        pts = edge.points
        for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False):
            for node_id, b in boxes.items():
                if node_id in (edge.source, edge.target):
                    continue
                crosses = (
                    min(x1, x2) < b.x + b.w
                    and max(x1, x2) > b.x
                    and min(y1, y2) < b.y + b.h
                    and max(y1, y2) > b.y
                )
                assert not crosses, (edge.id, node_id)
