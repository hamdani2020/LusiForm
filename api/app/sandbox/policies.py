"""The policies a partner creates in its sandbox account, derived from the template.

Two roles per partner, in the partner's account:

- the **plan role**: read-only. `terraform plan` refreshes state and reads what exists; it must
  not be able to change anything, so a compromised plan worker cannot write to the account.
- the **apply role**: the template's full permissions policy (`sandbox-policy.json`, generated
  from `inventory.json` by the startup-template spec), limited to the resource types the template
  creates.

Each role trusts exactly one Lusiform worker role (never an account root), requires the partner's
external id, and requires a session name that says which worker is calling, so CloudTrail tells
plan sessions from apply sessions and a plan session cannot be used where an apply session is
required.

`policies/<template>-<version>.json` is a vendored copy of the template's `sandbox-policy.json`
(the api image does not contain `templates/`); `tests/test_sandbox_policies.py` fails if it
differs from the template. A change to the template's resource types is a new template version,
and so a new file here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

POLICY_DIR = Path(__file__).with_name("policies")
MAX_DOCUMENT_CHARACTERS = 6144  # IAM's limit for a managed policy, without whitespace
READ_ACTION = re.compile(r"^[a-z0-9-]+:(Describe|Get|List|BatchGet)[A-Za-z0-9]*$")
# Reads that return secret material. Terraform's refresh does not need them.
NEVER_READ = frozenset({"secretsmanager:GetSecretValue", "kms:Decrypt", "ssm:GetParameter"})
PLAN_SESSION = "lusiform-plan-"
APPLY_SESSION = "lusiform-apply-"

Json = dict[str, Any]


class PolicyUnavailable(LookupError):
    """No vendored policy for this template version."""


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    name: str
    policy: Json

    @property
    def characters(self) -> int:
        return len(re.sub(r"\s", "", json.dumps(self.policy)))


@lru_cache
def apply_documents(template: str, version: str) -> tuple[PolicyDocument, ...]:
    path = POLICY_DIR / f"{template}-{version}.json"
    try:
        data = json.loads(path.read_text())
    except OSError as exc:
        raise PolicyUnavailable(f"{template} {version}") from exc
    return tuple(PolicyDocument(d["name"], d["policy"]) for d in data["documents"])


# The template's policy writes the account as this variable. IAM refuses it inside an ARN's account
# segment ("The policy failed legacy parsing", found by the live plan check), so the partner's own
# account id is written in when the policy is shown. The vendored file still equals the template's.
ACCOUNT_VARIABLE = "${aws:PrincipalAccount}"


def for_account(docs: tuple[PolicyDocument, ...], account_id: str) -> tuple[PolicyDocument, ...]:
    """The documents with the partner's account id in place of `${aws:PrincipalAccount}`."""
    if not re.fullmatch(r"\d{12}", account_id):
        raise ValueError("an AWS account id is 12 digits")
    return tuple(
        PolicyDocument(
            d.name,
            json.loads(json.dumps(d.policy).replace(ACCOUNT_VARIABLE, account_id)),
        )
        for d in docs
    )


def _as_list(value: Any) -> list[str]:
    return [value] if isinstance(value, str) else list(value)


def plan_documents(apply_docs: tuple[PolicyDocument, ...]) -> tuple[PolicyDocument, ...]:
    """The read-only subset: for each statement, only its Describe, Get, List and BatchGet
    actions (never a secret-reading one). Statements left with no action are dropped, and so are
    documents left with no statement. Resources and conditions are kept as the template has them."""
    out: list[PolicyDocument] = []
    for doc in apply_docs:
        statements: list[Json] = []
        for statement in doc.policy["Statement"]:
            if statement.get("Effect") != "Allow":
                continue
            actions = sorted(
                a
                for a in _as_list(statement["Action"])
                if READ_ACTION.fullmatch(a) and a not in NEVER_READ
            )
            if actions:
                statements.append({**statement, "Action": actions})
        if statements:
            out.append(
                PolicyDocument(
                    f"plan-{doc.name}",
                    {"Version": doc.policy["Version"], "Statement": statements},
                )
            )
    return tuple(out)


def trust_policy(worker_role_arn: str, external_id: str, session_prefix: str) -> Json:
    """Trust only `worker_role_arn`, only with the external id, only under a named session."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "LusiformWorker",
                "Effect": "Allow",
                "Principal": {"AWS": worker_role_arn},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"sts:ExternalId": external_id},
                    "StringLike": {"sts:RoleSessionName": f"{session_prefix}*"},
                },
            }
        ],
    }


def role_names(base: str) -> tuple[str, str]:
    """`(plan role name, apply role name)` for the admin's chosen base name."""
    return f"{base}Plan", f"{base}Apply"


def role_arn(account_id: str, name: str) -> str:
    return f"arn:aws:iam::{account_id}:role/{name}"


def terraform_snippet(
    *,
    base: str,
    plan_trust: Json,
    apply_trust: Json,
    plan_docs: tuple[PolicyDocument, ...],
    apply_docs: tuple[PolicyDocument, ...],
) -> str:
    """The same two roles as Terraform the partner can apply in the sandbox account."""
    plan_name, apply_name = role_names(base)

    def role_block(label: str, name: str, trust: Json, docs: tuple[PolicyDocument, ...]) -> str:
        lines = [
            f'resource "aws_iam_role" "{label}" {{',
            f'  name               = "{name}"',
            f"  assume_role_policy = jsonencode({json.dumps(trust, indent=2)})",
            "}",
            "",
        ]
        for doc in docs:
            res = f"{label}_{re.sub(r'[^a-z0-9]', '_', doc.name.lower())}"
            lines += [
                f'resource "aws_iam_policy" "{res}" {{',
                f'  name   = "{name}-{doc.name}"',
                f"  policy = jsonencode({json.dumps(doc.policy, indent=2)})",
                "}",
                "",
                f'resource "aws_iam_role_policy_attachment" "{res}" {{',
                f"  role       = aws_iam_role.{label}.name",
                f"  policy_arn = aws_iam_policy.{res}.arn",
                "}",
                "",
            ]
        return "\n".join(lines)

    return (
        "# The two roles Lusiform assumes in this account. Review before applying.\n\n"
        + role_block("lusiform_plan", plan_name, plan_trust, plan_docs)
        + role_block("lusiform_apply", apply_name, apply_trust, apply_docs)
    )
