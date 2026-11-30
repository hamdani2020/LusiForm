"""The policies and trust documents a partner creates in its sandbox account."""

import json
import re
from pathlib import Path

import pytest

from app.sandbox import policies

TEMPLATE_POLICY = Path("/app/templates/startup/1.0.0/sandbox-policy.json")
PLAN_WORKER = "arn:aws:iam::111111111111:role/lusiform-plan-worker"
APPLY_WORKER = "arn:aws:iam::111111111111:role/lusiform-apply-worker"
WRITE_VERBS = re.compile(
    r":(Create|Put|Delete|Update|Modify|Attach|Detach|Run|Start|Stop|Terminate|Tag|Untag|"
    r"Authorize|Revoke|Associate|Disassociate|Pass|Register|Deregister|Set|Add|Remove)"
)


def apply_actions() -> set[str]:
    return {
        a
        for d in policies.apply_documents("startup", "1.0.0")
        for s in d.policy["Statement"]
        for a in policies._as_list(s["Action"])
    }


def plan_actions() -> set[str]:
    docs = policies.plan_documents(policies.apply_documents("startup", "1.0.0"))
    return {a for d in docs for s in d.policy["Statement"] for a in policies._as_list(s["Action"])}


@pytest.mark.skipif(not TEMPLATE_POLICY.exists(), reason="templates are not mounted here")
def test_the_vendored_policy_equals_the_templates_own_file() -> None:
    template = json.loads(TEMPLATE_POLICY.read_text())
    vendored = json.loads((policies.POLICY_DIR / "startup-1.0.0.json").read_text())
    assert vendored == template


def test_every_document_fits_the_iam_size_limit() -> None:
    for doc in policies.apply_documents("startup", "1.0.0"):
        assert doc.characters <= policies.MAX_DOCUMENT_CHARACTERS, doc.name
    for doc in policies.plan_documents(policies.apply_documents("startup", "1.0.0")):
        assert doc.characters <= policies.MAX_DOCUMENT_CHARACTERS, doc.name


def test_the_plan_policy_is_read_only_and_a_subset_of_the_apply_policy() -> None:
    plan = plan_actions()
    assert plan, "a plan role with no permissions could not refresh anything"
    assert plan <= apply_actions()
    assert not [a for a in plan if WRITE_VERBS.search(a)]
    assert all(policies.READ_ACTION.fullmatch(a) for a in plan)


def test_the_plan_policy_cannot_read_secret_values() -> None:
    plan = plan_actions()
    assert not plan & policies.NEVER_READ
    assert "secretsmanager:GetSecretValue" not in plan
    assert "kms:Decrypt" not in plan


def test_the_plan_policy_keeps_resources_and_never_allows_everything() -> None:
    for doc in policies.plan_documents(policies.apply_documents("startup", "1.0.0")):
        for statement in doc.policy["Statement"]:
            assert statement["Effect"] == "Allow"
            assert "*" not in policies._as_list(statement["Action"])


@pytest.mark.parametrize(
    ("worker", "prefix"),
    [(PLAN_WORKER, policies.PLAN_SESSION), (APPLY_WORKER, policies.APPLY_SESSION)],
)
def test_the_trust_policy_names_one_worker_role_the_external_id_and_a_session(
    worker: str, prefix: str
) -> None:
    trust = policies.trust_policy(worker, "ext-id-123", prefix)
    (statement,) = trust["Statement"]
    assert statement["Principal"] == {"AWS": worker}
    assert not statement["Principal"]["AWS"].endswith(":root")
    assert statement["Action"] == "sts:AssumeRole"
    assert statement["Condition"]["StringEquals"] == {"sts:ExternalId": "ext-id-123"}
    assert statement["Condition"]["StringLike"] == {"sts:RoleSessionName": f"{prefix}*"}


def test_the_two_roles_have_different_names_and_session_prefixes() -> None:
    plan, apply = policies.role_names("LusiformSandbox")
    assert (plan, apply) == ("LusiformSandboxPlan", "LusiformSandboxApply")
    assert policies.PLAN_SESSION != policies.APPLY_SESSION


def test_the_terraform_snippet_creates_both_roles() -> None:
    docs = policies.apply_documents("startup", "1.0.0")
    text = policies.terraform_snippet(
        base="Acme",
        plan_trust=policies.trust_policy(PLAN_WORKER, "ext", policies.PLAN_SESSION),
        apply_trust=policies.trust_policy(APPLY_WORKER, "ext", policies.APPLY_SESSION),
        plan_docs=policies.plan_documents(docs),
        apply_docs=docs,
    )
    assert "AcmePlan" in text and "AcmeApply" in text
    assert text.count('resource "aws_iam_role"') == 2


def test_the_account_variable_is_replaced_because_iam_refuses_it_in_an_arn() -> None:
    docs = policies.apply_documents("startup", "1.0.0")
    assert policies.ACCOUNT_VARIABLE in json.dumps([d.policy for d in docs])  # the template's form
    for built in (
        policies.for_account(docs, "123456789012"),
        policies.for_account(policies.plan_documents(docs), "123456789012"),
    ):
        text = json.dumps([d.policy for d in built])
        assert policies.ACCOUNT_VARIABLE not in text
        assert "${" not in text
        assert ":123456789012:" in text
        for doc in built:
            assert doc.characters <= policies.MAX_DOCUMENT_CHARACTERS


@pytest.mark.parametrize("bad", ["", "1234", "12345678901x", "1234567890123"])
def test_for_account_needs_a_twelve_digit_account(bad: str) -> None:
    with pytest.raises(ValueError, match="12 digits"):
        policies.for_account(policies.apply_documents("startup", "1.0.0"), bad)
