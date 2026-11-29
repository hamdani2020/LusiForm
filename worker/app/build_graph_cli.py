"""Build an architecture graph from a parameter file and print it. For tooling, not the worker.

    docker compose run --rm --no-deps worker python -m app.build_graph_cli \\
        --params params.json --region us-east-1 [--version 1.0.0] > graph.json

`params.json` holds `{"network": {...}, "compute": {...}, ...}`; missing parameters take the
template defaults and the result is validated against the template schema. The output is the
canonical graph, the same bytes the worker uploads. The estimate accuracy harness
(`api/tools/estimate_accuracy.py`) uses graphs made this way.
"""

import argparse
import json
import sys
from pathlib import Path

from template_tools.schema import apply_defaults, load_schema, validate_parameters

from app.config import WorkerSettings
from app.graph import build_graph, canonical_bytes


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--params", type=Path, required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--template", default="startup")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--templates-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.templates_dir or WorkerSettings.model_fields["templates_dir"].default
    template_dir = Path(root) / args.template / args.version
    schema = load_schema(template_dir / "schema.json")
    params = apply_defaults(schema, json.loads(args.params.read_text()))
    errors = validate_parameters(schema, params)
    if errors:
        for error in errors:
            print(error.message, file=sys.stderr)
        return 2
    inventory = json.loads((template_dir / "inventory.json").read_text())
    graph = build_graph(inventory, params, region=args.region, template_version=args.version)
    sys.stdout.buffer.write(canonical_bytes(graph))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
