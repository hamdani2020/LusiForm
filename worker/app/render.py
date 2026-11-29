"""The Terraform renderer.

`render_project(graph, template_dir, ...)` turns an architecture graph into the files of a
Terraform project: `{path: bytes}`, sorted by path. It is a pure function: no clock, no
environment, no randomness, no network. The same graph and display values always give the
same bytes, so a rendered project can be compared with a golden file or re-rendered later and
hashed to prove nothing changed.

What it reads:

- The module inputs come from `graph["modules"]`, not from raw parameters, so the graph is the
  single source for Terraform and for the diagram.
- `template_dir` holds the root templates (`root/*.tmpl`) and the static modules
  (`modules/*/*.tf`). Only `modules/<name>/*.tf` is copied; module tests and fixtures never
  reach a rendered project.
- The display names (project and customer) appear in the README only, escaped for Markdown.
  They are never used in a path or a resource name; `name_prefix` comes from the project id
  (`name_prefix_for`) and is checked against the template's prefix rule. Intake notes are not
  an input at all.

The Jinja2 environment is the contract the root templates are written against: strict
undefined names, no autoescape (the output is HCL and Markdown, not HTML), a trailing newline
kept (so `terraform fmt -check` passes), no whitespace trimming, and no globals (Jinja's
default `lipsum` is random and `range`/`dict` are not needed).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined

from app.graph import Graph, graph_sha256

MANIFEST_SCHEMA = "lusiform.manifest/1"

ROOT_TEMPLATES = (
    "main.tf",
    "variables.tf",
    "outputs.tf",
    "terraform.tfvars.example",
    "README.md",
)

# The names the root templates may use. A test checks the templates use nothing else, so the
# context stays small and explicit.
CONTEXT_NAMES = (
    "template_version",
    "terraform_constraint",
    "aws_provider_constraint",
    "region",
    "name_prefix",
    "project_name",
    "customer_name",
    "modules",
)

# The template's own rule: `lf-` and lowercase letters, digits, hyphens, 4 to 24 characters in
# all, not ending in a hyphen. Production prefixes are `name_prefix_for(project_id)`.
_NAME_PREFIX = re.compile(r"^(?=.{4,24}$)lf-[a-z0-9-]*[a-z0-9]$")
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>~])")


class RenderError(ValueError):
    """The graph, template or display values cannot be rendered. Safe to show to a user."""


def name_prefix_for(project_id: uuid.UUID) -> str:
    """`lf-` and the first eight hex digits of the project id. Never typed text."""
    return f"lf-{project_id.hex[:8]}"


def escape_markdown(text: str) -> str:
    """Backslash-escape Markdown syntax so display text cannot change the document."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", text).replace("\r", " ").replace("\n", " ")


def environment() -> Environment:
    env = Environment(
        undefined=StrictUndefined,
        autoescape=False,  # noqa: S701 - the output is HCL and Markdown, not HTML
        keep_trailing_newline=True,
    )
    env.globals.clear()  # no `lipsum`, `range`, `dict`, `cycler`, `joiner` or `namespace`
    return env


def _template_meta(template_dir: Path) -> dict[str, Any]:
    try:
        meta: dict[str, Any] = json.loads((template_dir / "template.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RenderError("the template version cannot be read") from exc
    return meta


def build_context(
    graph: Mapping[str, Any],
    template_dir: Path,
    *,
    name_prefix: str,
    project_name: str,
    customer_name: str,
) -> dict[str, Any]:
    """The values the root templates may use. Exactly `CONTEXT_NAMES`."""
    meta = _template_meta(template_dir)
    if meta.get("version") != graph.get("template_version"):
        raise RenderError("the graph was built for a different template version")
    if not _NAME_PREFIX.fullmatch(name_prefix):
        raise RenderError(
            "name_prefix must be 'lf-' followed by lowercase letters, digits or hyphens"
        )
    return {
        "template_version": meta["version"],
        "terraform_constraint": meta["terraform"],
        "aws_provider_constraint": meta["aws_provider"],
        "region": graph["region"],
        "name_prefix": name_prefix,
        "project_name": escape_markdown(project_name),
        "customer_name": escape_markdown(customer_name),
        "modules": graph["modules"],
    }


def render_project(
    graph: Graph,
    template_dir: Path,
    *,
    name_prefix: str,
    project_name: str,
    customer_name: str,
) -> dict[str, bytes]:
    """The Terraform project for a graph, as `{path: bytes}` sorted by path (`/` separators)."""
    context = build_context(
        graph,
        template_dir,
        name_prefix=name_prefix,
        project_name=project_name,
        customer_name=customer_name,
    )
    env = environment()
    files: dict[str, bytes] = {}

    for name in ROOT_TEMPLATES:
        source = (template_dir / "root" / f"{name}.tmpl").read_text(encoding="utf-8")
        files[name] = env.from_string(source).render(**context).encode("utf-8")

    modules_dir = template_dir / "modules"
    for module in sorted(p for p in modules_dir.iterdir() if p.is_dir()):
        for tf_file in sorted(module.glob("*.tf")):
            files[f"modules/{module.name}/{tf_file.name}"] = tf_file.read_bytes()

    return dict(sorted(files.items()))


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def project_sha256(files: Mapping[str, bytes]) -> str:
    """One hash for a whole project: its sorted `{path: sha256}` map, canonically serialized."""
    listing = {path: sha256_hex(content) for path, content in sorted(files.items())}
    return sha256_hex(json.dumps(listing, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def build_manifest(graph: Graph, files: Mapping[str, bytes]) -> bytes:
    """`manifest.json`: template version, parameters, graph hash and the hash of every file.

    Deterministic: sorted keys, sorted paths, no timestamps (job times live in the database).
    The manifest does not list itself.
    """
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "template": graph["template"],
        "template_version": graph["template_version"],
        "region": graph["region"],
        "parameters": graph["modules"],
        "graph_sha256": graph_sha256(graph),
        "files": {path: sha256_hex(content) for path, content in sorted(files.items())},
    }
    text = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)
    return (text + "\n").encode("utf-8")
