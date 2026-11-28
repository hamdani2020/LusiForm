"""Export the intake JSON Schema for the web app.

The web form validates against this file, so the API and UI share one definition.

    python -m tools.export_intake_schema           # write the web copy
    python -m tools.export_intake_schema --check   # exit 1 if the web copy differs
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.intake import Intake

# The api container mounts web/src/generated at /app/web/src/generated.
WEB_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "web/src/generated/intake.schema.json"


def render_schema() -> str:
    """Deterministic JSON text: sorted keys, fixed indent, trailing newline."""
    schema: dict[str, Any] = Intake.model_json_schema(mode="validation")
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the web copy is stale")
    args = parser.parse_args(argv)
    expected = render_schema()
    if args.check:
        actual = WEB_SCHEMA_PATH.read_text() if WEB_SCHEMA_PATH.exists() else None
        if actual != expected:
            print(
                f"{WEB_SCHEMA_PATH} is out of date; run: "
                "docker compose run --rm api python -m tools.export_intake_schema",
                file=sys.stderr,
            )
            return 1
        return 0
    WEB_SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEB_SCHEMA_PATH.write_text(expected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
