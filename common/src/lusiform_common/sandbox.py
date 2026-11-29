"""What the sandbox plan and apply workers and the API must agree on.

- `plan_hash`: the one hash an approval names. Parts are labelled and length-prefixed so a value
  cannot be moved from one part into another and give the same hash.
- scrubbing: `redact_sensitive` and `scrub_text` keep secret values out of plan output, logs and
  stored outputs.
- `parse_role_arn`: the account a role ARN belongs to.

Nothing here talks to AWS or to a database.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

HASH_DOMAIN = b"lusiform.plan-hash/1"
REDACTED = "(sensitive value)"
ROLE_ARN = re.compile(r"^arn:aws:iam::(\d{12}):role/([A-Za-z0-9+=,.@_-]{1,64})$")
ACCOUNT_ID = re.compile(r"^\d{12}$")
# The role names are `<base>Plan` and `<base>Apply`; the base is chosen by the admin.
ROLE_BASE = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,56}$")


def _part(label: str, value: bytes) -> bytes:
    name = label.encode("ascii")
    return b"%d:%s=%d:" % (len(name), name, len(value)) + value


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def plan_hash(
    *,
    manifest_sha256: str,
    variables: Mapping[str, Any],
    lock_sha256: str,
    state_serial: int,
    account_id: str,
    region: str,
    terraform_version: str,
) -> str:
    """SHA-256 over the rendered files, the variables, the provider lock file, the state serial,
    the account, the region and the Terraform version.

    Each part is written as `<len(label)>:<label>=<len(value)>:<value>`, so `("ab", "c")` and
    `("a", "bc")` cannot collide, and a changed serial, account, region or version changes the
    hash. The order of the parts is fixed.
    """
    parts = [
        ("manifest", manifest_sha256),
        ("variables", canonical_json(dict(variables))),
        ("lock", lock_sha256),
        ("serial", str(int(state_serial))),
        ("account", account_id),
        ("region", region),
        ("terraform", terraform_version),
    ]
    body = HASH_DOMAIN + b"".join(_part(label, value.encode("utf-8")) for label, value in parts)
    return hashlib.sha256(body).hexdigest()


def state_key(partner_id: Any, project_id: Any, version_number: int) -> str:
    """Where a version's Terraform state lives in the state bucket. Ids and a number only."""
    return f"{partner_id}/{project_id}/v{version_number}/terraform.tfstate"


def sandbox_prefix(partner_id: Any, project_id: Any, version_number: int, plan_id: Any) -> str:
    """The folder one plan's files live in, inside the artifact bucket's version prefix."""
    return f"{partner_id}/{project_id}/v{version_number}/sandbox/{plan_id}/"


PLAN_FILE = "tfplan"
PLAN_TEXT = "plan.txt"
PLAN_JSON = "plan.json"
APPLY_LOG = "apply.log"


def external_id_name(partner_id: Any) -> str:
    """The Secrets Manager name of a partner's sandbox external id."""
    return f"lusiform/{partner_id}/sandbox-external-id"


def parse_role_arn(arn: str) -> tuple[str, str] | None:
    """`(account id, role name)` of an IAM role ARN, or None if it is not one."""
    match = ROLE_ARN.fullmatch(arn)
    return None if match is None else (match.group(1), match.group(2))


# -- scrubbing --------------------------------------------------------------------------------


def redact_sensitive(values: Any, sensitive: Any) -> Any:
    """`values` with every leaf marked in `sensitive` replaced by `REDACTED`.

    `sensitive` mirrors the shape of `values` the way Terraform's plan JSON does
    (`after_sensitive`, `sensitive_values`): `True` marks a whole subtree, a dict or list marks
    parts of one. A subtree marked sensitive that has any value is replaced entirely.
    """
    if sensitive is True:
        return REDACTED if values is not None else None
    if isinstance(values, dict) and isinstance(sensitive, dict):
        return {k: redact_sensitive(v, sensitive.get(k)) for k, v in values.items()}
    if isinstance(values, list) and isinstance(sensitive, list):
        return [
            redact_sensitive(v, sensitive[i] if i < len(sensitive) else None)
            for i, v in enumerate(values)
        ]
    return values


def sensitive_leaves(values: Any, sensitive: Any) -> set[str]:
    """The text of every scalar `values` holds at a position `sensitive` marks."""
    found: set[str] = set()

    def walk(v: Any, s: Any, marked: bool) -> None:
        marked = marked or s is True
        if isinstance(v, dict):
            for key, item in v.items():
                sub = s.get(key) if isinstance(s, dict) else None
                walk(item, sub, marked)
        elif isinstance(v, list):
            for i, item in enumerate(v):
                sub = s[i] if isinstance(s, list) and i < len(s) else None
                walk(item, sub, marked)
        elif marked and v is not None and not isinstance(v, bool):
            text = str(v)
            if len(text) >= 4:  # shorter values would blank out ordinary words
                found.add(text)

    walk(values, sensitive, False)
    return found


def redact_plan_json(plan: Mapping[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """A copy of `terraform show -json` output with sensitive values replaced, and the set of
    secret strings that were removed (used to scrub the text output and the apply log)."""
    secrets: set[str] = set()
    out: dict[str, Any] = json.loads(json.dumps(plan))  # deep copy

    # `resource_drift` (changes made outside Terraform) has the same shape as `resource_changes`.
    for change in [*out.get("resource_changes", []), *out.get("resource_drift", [])]:
        body = change.get("change", {})
        for side in ("before", "after"):
            marks = body.get(f"{side}_sensitive")
            if side in body and marks is not None:
                secrets |= sensitive_leaves(body[side], marks)
                body[side] = redact_sensitive(body[side], marks)
    for change in out.get("output_changes", {}).values():
        for side in ("before", "after"):
            if change.get(f"{side}_sensitive") is True and change.get(side) is not None:
                secrets |= sensitive_leaves(change[side], True)
                change[side] = REDACTED

    def walk_module(module: Mapping[str, Any]) -> None:
        for resource in module.get("resources", []):
            marks = resource.get("sensitive_values")
            if "values" in resource and marks is not None:
                secrets.update(sensitive_leaves(resource["values"], marks))
                resource["values"] = redact_sensitive(resource["values"], marks)
        for child in module.get("child_modules", []):
            walk_module(child)

    for section in ("planned_values", "prior_state"):
        block = out.get(section)
        if section == "prior_state" and isinstance(block, dict):
            block = block.get("values")
        if isinstance(block, dict) and isinstance(block.get("root_module"), dict):
            walk_module(block["root_module"])
    return out, secrets


def scrub_text(text: str, secrets: Iterable[str]) -> str:
    """`text` with every secret replaced. Longest first, so a secret that contains another is
    removed whole."""
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return text


def non_sensitive_outputs(outputs: Mapping[str, Any]) -> dict[str, Any]:
    """The values of `terraform output -json` that are not marked sensitive. A sensitive output
    is dropped entirely (not even its name is kept with a value)."""
    kept: dict[str, Any] = {}
    for name, body in outputs.items():
        if not isinstance(body, dict) or body.get("sensitive") is not False:
            continue  # sensitive, or not in the shape Terraform prints: drop it
        kept[str(name)] = body.get("value")
    return kept
