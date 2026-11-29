"""Generate `app/resources/checkov-severity.json` for the installed (pinned) Checkov.

    docker compose run --rm --no-deps worker python -m tools.generate_severity_map [--check]

It lists every Terraform check of the installed Checkov (`checkov --list --framework terraform`,
which is offline), classifies each by its policy text with the rules below, then applies the
template review's overrides from `templates/startup/<version>/fixtures/checkov-accepted.json`.
`--check` writes nothing and fails if the committed file differs, so CI notices a stale map.

The classification is a first version for the AWS expert to review (design open question 1);
the reviewer reads `checks` and `rule_basis`. In order, the first rule that applies wins:

1. A template override (the review's recorded decision, with its reason).
2. HIGH when the policy is about public exposure, open ingress, wildcard IAM, plain-text
   secrets, missing authentication, or encryption in transit.
3. MEDIUM when it is about the customer's choice of encryption key (CMK) rather than whether
   data is encrypted at all.
4. HIGH when it is about encryption at rest.
5. LOW when it is about logging, retention, monitoring, tags or descriptions.
6. MEDIUM when it is housekeeping with a security flavour: versioning, backups, deletion
   protection, multi-AZ, minor-version upgrades, tracing and similar.
7. HIGH for anything else. Unknown means blocking.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from app.severity import HIGH, LOW, MAP_PATH, MEDIUM

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
SCHEMA = "lusiform.checkov-severity/1"

_EXPOSURE = re.compile(
    r"public|0\.0\.0\.0|unrestricted|ingress|egress|internet|wildcard|\*|full.?admin|"
    r"admin(istrator)? (access|privileges)|privilege escalation|permissions management|"
    r"write access|data exfiltration|resource exposure|cross.?account|"
    r"password|secret|credential|access key|hardcoded|hard-coded|plaintext|plain.?text|"
    r"\bmfa\b|root account|authenticat|authoriz|"
    r"\bssl\b|\btls\b|\bhttps\b|in transit|secure transport|insecure|"
    r"imdsv1|metadata service|open to"
)
_KEY_CHOICE = re.compile(r"\b(cmk|customer.?managed|customer master|kms key|kms cmk)\b")
_ENCRYPTION = re.compile(r"encrypt|kms")
_LOGGING = re.compile(
    r"\blog|logging|retention|monitor|alarm|notification|metric|\btag|description|"
    r"audit|trail|flow ?log|cloudwatch|insights|x-ray|tracing"
)
_HOUSEKEEPING = re.compile(
    r"version|backup|snapshot|deletion|termination protection|multi.?az|minor|lifecycle|"
    r"rotation|replication|redundan|availability|auto.?scal|dead.?letter|dlq|"
    r"waf|shield|default (security group|vpc)|ebs.?optimi|ecr|image scan|immutable"
)


def classify(check_id: str, policy: str) -> tuple[str, str]:
    """(severity, rule) for a check from its policy text."""
    text = policy.lower()
    if _EXPOSURE.search(text):
        return HIGH, "exposure, secrets, authentication or transport"
    if _ENCRYPTION.search(text):
        if _KEY_CHOICE.search(text):
            return MEDIUM, "encryption key choice (CMK)"
        return HIGH, "encryption at rest"
    if _LOGGING.search(text):
        return LOW, "logging, retention, monitoring or tags"
    if _HOUSEKEEPING.search(text):
        return MEDIUM, "resilience and housekeeping"
    return HIGH, "unclassified: blocks by default"


def list_checks() -> dict[str, str]:
    """Every Terraform check id of the installed Checkov, with its policy text."""
    out = subprocess.run(  # noqa: S603
        ["checkov", "--list", "--framework", "terraform"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    ).stdout
    checks: dict[str, str] = {}
    for line in out.splitlines():
        if not line.startswith("|") or "CKV" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        checks.setdefault(cells[1], cells[4])
    if not checks:
        raise SystemExit("checkov --list printed no checks")
    return dict(sorted(checks.items()))


def checkov_version() -> str:
    out = subprocess.run(  # noqa: S603
        ["checkov", "--version"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return out.strip().splitlines()[-1].strip()


def overrides() -> dict[str, dict[str, str]]:
    """The template review's recorded decisions, from every template version's accepted file."""
    out: dict[str, dict[str, str]] = {}
    for path in sorted(TEMPLATES.glob("startup/*/fixtures/checkov-accepted.json")):
        data = json.loads(path.read_text())
        for check_id, entry in data["accepted"].items():
            out[check_id] = {
                "severity": entry["severity"],
                "reason": entry["reason"],
                "source": f"template {data['version']} review",
            }
    return out


def build() -> dict[str, object]:
    version = checkov_version()
    listed = list_checks()
    decided = overrides()
    checks: dict[str, str] = {}
    basis: dict[str, str] = {}
    for check_id, policy in listed.items():
        if check_id in decided:
            checks[check_id] = decided[check_id]["severity"]
            basis[check_id] = "override"
        else:
            checks[check_id], basis[check_id] = classify(check_id, policy)
    counts = {s: sum(1 for v in checks.values() if v == s) for s in (HIGH, MEDIUM, LOW)}
    return {
        "schema": SCHEMA,
        "checkov": version,
        "notes": [
            "Generated by tools/generate_severity_map.py from `checkov --list`. Do not edit.",
            "Open-source Checkov reports no severity, so this map is Lusiform's. First version: "
            "the AWS expert reviews it with the template (design open question 1).",
            "A failing check that is not listed is treated as HIGH.",
            "Rules, in order: override, exposure/secrets/transport HIGH, key choice MEDIUM, "
            "encryption at rest HIGH, logging/retention/tags LOW, housekeeping MEDIUM, else HIGH.",
        ],
        "totals": {**counts, "checks": len(checks)},
        "overrides": decided,
        "rule_basis": basis,
        "checks": checks,
    }


def render(data: dict[str, object]) -> str:
    return json.dumps(data, indent=2, sort_keys=False) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed file differs")
    args = parser.parse_args(argv)
    text = render(build())
    if args.check:
        if MAP_PATH.read_text() != text:
            print("checkov-severity.json is out of date; regenerate it and review the diff")
            return 1
        print("checkov-severity.json is up to date")
        return 0
    MAP_PATH.write_text(text)
    print(f"wrote {MAP_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
