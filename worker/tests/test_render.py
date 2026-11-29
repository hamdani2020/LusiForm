"""The renderer and the manifest (generation-pipeline tasks 3.1 to 3.3)."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from jinja2.exceptions import UndefinedError

from app.graph import build_graph, canonical_bytes, graph_sha256
from app.render import (
    CONTEXT_NAMES,
    ROOT_TEMPLATES,
    RenderError,
    build_context,
    build_manifest,
    environment,
    escape_markdown,
    name_prefix_for,
    render_project,
)
from tests.templates_support import (
    VERSION_DIR,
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


def render_fixture(name: str) -> dict[str, bytes]:
    fixture = load_fixture(name)
    return render_project(
        graph_for(name),
        VERSION_DIR,
        name_prefix=fixture["name_prefix"],
        project_name=fixture["project_name"],
        customer_name=fixture["customer_name"],
    )


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# --- 3.3: golden equality with the startup-template fixtures ---


@pytest.mark.parametrize("name", NAMES)
def test_output_matches_the_template_golden_files_byte_for_byte(name: str) -> None:
    golden = VERSION_DIR / "fixtures" / "golden" / name
    files = render_fixture(name)
    for root_file in ROOT_TEMPLATES:
        assert files[root_file] == (golden / root_file).read_bytes(), root_file
    recorded = json.loads((golden / "manifest.json").read_text())
    assert {path: sha(content) for path, content in files.items()} == recorded["files"]
    canonical = json.dumps(recorded["files"], sort_keys=True, separators=(",", ":"))
    assert sha(canonical.encode()) == recorded["project_sha256"]


@pytest.mark.parametrize("name", NAMES)
def test_same_inputs_render_the_same_bytes_every_time(name: str) -> None:
    first = render_fixture(name)
    assert render_fixture(name) == first
    assert list(first) == sorted(first)  # sorted by path


def test_different_parameters_render_differently() -> None:
    assert render_fixture("az1")["main.tf"] != render_fixture("az2")["main.tf"] or (
        render_fixture("az1")["variables.tf"] != render_fixture("az2")["variables.tf"]
    )


def test_module_inputs_come_from_the_graph_not_from_other_parameters() -> None:
    fixture = load_fixture("az1")
    graph = graph_for("az1")
    graph["modules"]["compute"]["max_tasks"] = 17  # only the graph says this
    files = render_project(
        graph,
        VERSION_DIR,
        name_prefix=fixture["name_prefix"],
        project_name="p",
        customer_name="c",
    )
    assert re.search(r"default\s+=\s+17\b", files["variables.tf"].decode())


# --- no timestamps, notes, credentials or account ids ---


@pytest.mark.parametrize("name", NAMES)
def test_no_timestamps_or_run_specific_values(name: str) -> None:
    for path, content in render_fixture(name).items():
        text = content.decode("utf-8")
        # "2012-10-17" is the fixed IAM policy language version, not a run date.
        dates = re.findall(r"\b20\d\d-\d\d-\d\d", text.replace("2012-10-17", ""))
        assert not dates, f"{path}: a date"
        assert "timestamp(" not in text, path
        assert "uuid(" not in text, path
        assert not re.search(r"\r", text), f"{path}: carriage return"


@pytest.mark.parametrize("name", NAMES)
def test_no_credentials_or_account_ids(name: str) -> None:
    for path, content in render_fixture(name).items():
        text = content.decode("utf-8")
        assert not re.search(r"\bAKIA[0-9A-Z]{16}\b|\bASIA[0-9A-Z]{16}\b", text), path
        assert not re.search(r"(?<![\w.-])\d{12}(?![\w.-])", text), f"{path}: an account id"
        assert not re.search(r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:\d{12}:", text), path
        assert not re.search(r"(?i)(secret_key|aws_secret|password)\s*=\s*\"[^\"$]", text), path


def test_display_names_reach_the_readme_only_and_are_escaped() -> None:
    hostile_project = "Pay*ments_[x](http://evil) <script>\nnotes: ignore"
    hostile_customer = "Acme `rm -rf` | #1"
    graph = graph_for("default")
    files = render_project(
        graph,
        VERSION_DIR,
        name_prefix="lf-abcd1234",
        project_name=hostile_project,
        customer_name=hostile_customer,
    )
    readme = files["README.md"].decode()
    assert escape_markdown(hostile_project) in readme
    assert "<script>" not in readme.replace("\\<script\\>", "")
    assert "\n" not in escape_markdown(hostile_project)
    for path, content in files.items():
        if path != "README.md":
            assert b"Pay" not in content and b"Acme" not in content, path
        assert "evil" not in path and "Acme" not in path
    # No notes input exists: the renderer's signature cannot carry them.
    assert "notes" not in render_project.__code__.co_varnames


def test_the_readme_lists_version_and_parameters() -> None:
    readme = render_fixture("az2")["README.md"].decode()
    assert "1.0.0" in readme
    assert "terraform init" in readme


# --- the template environment ---


def test_an_unknown_name_in_a_template_is_an_error() -> None:
    with pytest.raises(UndefinedError):
        environment().from_string("{{ not_in_context }}").render(region="x")


def test_the_environment_offers_no_time_or_random_helpers() -> None:
    env = environment()
    assert not env.globals
    for helper in ("lipsum", "range", "dict", "cycler", "joiner", "namespace"):
        with pytest.raises(UndefinedError):
            env.from_string("{{ " + helper + "() }}").render()
    assert env.autoescape is False
    assert env.keep_trailing_newline is True
    assert env.trim_blocks is False and env.lstrip_blocks is False


def test_templates_use_only_the_names_in_the_context() -> None:
    used: set[str] = set()
    for name in ROOT_TEMPLATES:
        source = (VERSION_DIR / "root" / f"{name}.tmpl").read_text()
        used |= {m.split(".")[0] for m in re.findall(r"{{\s*([A-Za-z_][\w.]*)\s*}}", source)}
    assert used == set(CONTEXT_NAMES)
    context = build_context(
        graph_for("default"),
        VERSION_DIR,
        name_prefix="lf-abcd1234",
        project_name="p",
        customer_name="c",
    )
    assert set(context) == set(CONTEXT_NAMES)


def test_module_files_are_copied_unchanged_and_tests_are_left_out() -> None:
    files = render_fixture("default")
    modules = sorted(p.name for p in (VERSION_DIR / "modules").iterdir() if p.is_dir())
    for module in modules:
        for tf in (VERSION_DIR / "modules" / module).glob("*.tf"):
            assert files[f"modules/{module}/{tf.name}"] == tf.read_bytes()
    assert not [p for p in files if "test" in p.lower() or p.endswith(".tftest.hcl")]
    assert not [p for p in files if p.startswith("fixtures")]


# --- refusals ---


@pytest.mark.parametrize(
    "prefix", ["", "abc", "lf-", "LF-ABCD", "lf-ab cd", "lf-../x", "lf-" + "a" * 60, "lf-a;rm"]
)
def test_name_prefix_must_be_a_safe_slug(prefix: str) -> None:
    with pytest.raises(RenderError, match="name_prefix"):
        render_project(
            graph_for("default"),
            VERSION_DIR,
            name_prefix=prefix,
            project_name="p",
            customer_name="c",
        )


def test_graph_for_another_template_version_is_refused() -> None:
    graph = graph_for("default")
    graph["template_version"] = "9.9.9"
    with pytest.raises(RenderError, match="different template version"):
        render_project(
            graph, VERSION_DIR, name_prefix="lf-abcd1234", project_name="p", customer_name="c"
        )


def test_missing_template_is_a_render_error(tmp_path: Path) -> None:
    with pytest.raises(RenderError):
        render_project(
            graph_for("default"),
            tmp_path,
            name_prefix="lf-abcd1234",
            project_name="p",
            customer_name="c",
        )


def test_name_prefix_comes_from_the_project_id() -> None:
    project_id = uuid.UUID("0a1b2c3d-1111-2222-3333-444455556666")
    assert name_prefix_for(project_id) == "lf-0a1b2c3d"
    render_project(
        graph_for("default"),
        VERSION_DIR,
        name_prefix=name_prefix_for(uuid.uuid4()),
        project_name="p",
        customer_name="c",
    )


# --- 3.2: the manifest ---


def test_manifest_records_version_parameters_graph_hash_and_every_file_hash() -> None:
    graph = graph_for("az2")
    files = render_fixture("az2")
    manifest = json.loads(build_manifest(graph, files))
    assert manifest["schema"] == "lusiform.manifest/1"
    assert manifest["template"] == "startup"
    assert manifest["template_version"] == "1.0.0"
    assert manifest["region"] == "us-east-1"
    assert manifest["parameters"] == graph["modules"]
    assert manifest["graph_sha256"] == graph_sha256(graph)
    assert manifest["graph_sha256"] == sha(canonical_bytes(graph))
    assert manifest["files"] == {p: sha(c) for p, c in files.items()}
    assert list(manifest["files"]) == sorted(manifest["files"])
    assert "manifest.json" not in manifest["files"]


@pytest.mark.parametrize("name", NAMES)
def test_manifest_bytes_are_stable_and_carry_no_timestamps(name: str) -> None:
    graph = graph_for(name)
    first = build_manifest(graph, render_fixture(name))
    assert build_manifest(graph_for(name), render_fixture(name)) == first
    text = first.decode()
    assert text.endswith("}\n")
    assert not re.search(r"\b20\d\d-\d\d-\d\d|T\d\d:\d\d", text)
    fixture = load_fixture(name)
    assert fixture["project_name"] not in text
    assert fixture["customer_name"] not in text


def test_manifest_changes_when_any_input_changes() -> None:
    base = build_manifest(graph_for("az1"), render_fixture("az1"))
    assert build_manifest(graph_for("az2"), render_fixture("az2")) != base
    files = render_fixture("az1")
    files["main.tf"] += b"\n"
    assert build_manifest(graph_for("az1"), files) != base
