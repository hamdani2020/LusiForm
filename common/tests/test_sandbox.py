"""The plan hash and the scrubbers (sandbox-deployment tasks 3.1, 3.5, 9.3)."""

import json
from typing import Any

import pytest

from lusiform_common.sandbox import (
    REDACTED,
    non_sensitive_outputs,
    parse_role_arn,
    plan_hash,
    redact_plan_json,
    redact_sensitive,
    scrub_text,
    sensitive_leaves,
)

BASE: dict[str, Any] = {
    "manifest_sha256": "a" * 64,
    "variables": {"container_image": "registry.example.com/app:1.0.0", "container_port": 8080},
    "lock_sha256": "b" * 64,
    "state_serial": 7,
    "account_id": "123456789012",
    "region": "us-east-1",
    "terraform_version": "1.10.5",
}


def test_the_same_inputs_give_the_same_hash() -> None:
    assert plan_hash(**BASE) == plan_hash(
        **{**BASE, "variables": dict(reversed(BASE["variables"].items()))}
    )
    assert len(plan_hash(**BASE)) == 64


@pytest.mark.parametrize(
    ("part", "other"),
    [
        ("manifest_sha256", "c" * 64),
        (
            "variables",
            {"container_image": "registry.example.com/app:1.0.1", "container_port": 8080},
        ),
        ("lock_sha256", "d" * 64),
        ("state_serial", 8),
        ("account_id", "123456789013"),
        ("region", "us-west-2"),
        ("terraform_version", "1.10.6"),
    ],
)
def test_every_part_changes_the_hash(part: str, other: Any) -> None:
    assert plan_hash(**{**BASE, part: other}) != plan_hash(**BASE)


def test_a_variable_added_or_changed_in_type_changes_the_hash() -> None:
    base = plan_hash(**BASE)
    assert plan_hash(**{**BASE, "variables": {**BASE["variables"], "extra": "x"}}) != base
    assert (
        plan_hash(**{**BASE, "variables": {**BASE["variables"], "container_port": "8080"}}) != base
    )


def test_length_prefixing_stops_a_value_moving_between_parts() -> None:
    # The region's last character moved to the front of the Terraform version, and the account
    # and region shifted the same way: the plain concatenation is identical, the hash is not.
    a = plan_hash(**{**BASE, "region": "us-east-1", "terraform_version": "1.10.5"})
    b = plan_hash(**{**BASE, "region": "us-east-", "terraform_version": "11.10.5"})
    assert a != b
    c = plan_hash(**{**BASE, "account_id": "123456789012", "region": "us-east-1"})
    d = plan_hash(**{**BASE, "account_id": "12345678901", "region": "2us-east-1"})
    assert c != d


def test_a_serial_of_ten_is_not_a_serial_of_one_followed_by_zero_elsewhere() -> None:
    assert plan_hash(**{**BASE, "state_serial": 10}) != plan_hash(**{**BASE, "state_serial": 1})


@pytest.mark.parametrize(
    ("arn", "expected"),
    [
        ("arn:aws:iam::123456789012:role/LusiformPlan", ("123456789012", "LusiformPlan")),
        ("arn:aws:iam::123456789012:role/path/Role", None),
        ("arn:aws:iam::12345:role/R", None),
        ("arn:aws:iam::123456789012:root", None),
        ("arn:aws-cn:iam::123456789012:role/R", None),
        ("arn:aws:iam::123456789012:role/R\nx", None),
    ],
)
def test_role_arns(arn: str, expected: tuple[str, str] | None) -> None:
    assert parse_role_arn(arn) == expected


# --- scrubbing ---------------------------------------------------------------------------------


def test_sensitive_marks_blank_whole_subtrees_and_leaves() -> None:
    values = {
        "password": "hunter2-secret",
        "name": "db",
        "tags": {"a": "x"},
        "list": ["p1p1p1", "ok"],
    }
    marks = {"password": True, "list": [True, False]}
    assert redact_sensitive(values, marks) == {
        "password": REDACTED,
        "name": "db",
        "tags": {"a": "x"},
        "list": [REDACTED, "ok"],
    }
    assert sensitive_leaves(values, marks) == {"hunter2-secret", "p1p1p1"}


def test_short_sensitive_values_are_not_added_to_the_secret_set() -> None:
    assert sensitive_leaves({"x": "ab"}, {"x": True}) == set()


def plan_with_secrets() -> dict[str, Any]:
    return {
        "resource_changes": [
            {
                "address": "module.database.aws_db_instance.this",
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": {"identifier": "lf-db", "password": "S3CRET-pass-1", "port": 5432},
                    "after_sensitive": {"password": True},
                },
            }
        ],
        "output_changes": {
            "token": {"after": "OUTSECRET-9", "after_sensitive": True, "actions": ["create"]},
            "dns": {"after": "alb.example.com", "after_sensitive": False, "actions": ["create"]},
        },
        "planned_values": {
            "root_module": {
                "resources": [
                    {
                        "address": "x",
                        "values": {"secret_string": "PLANNED-SECRET-2", "name": "n"},
                        "sensitive_values": {"secret_string": True},
                    }
                ],
                "child_modules": [
                    {
                        "resources": [
                            {
                                "values": {"k": "CHILD-SECRET-3"},
                                "sensitive_values": {"k": True},
                            }
                        ]
                    }
                ],
            }
        },
        "prior_state": {
            "values": {
                "root_module": {
                    "resources": [
                        {"values": {"p": "PRIOR-SECRET-4"}, "sensitive_values": {"p": True}}
                    ]
                }
            }
        },
    }


def test_a_plan_is_redacted_everywhere_a_secret_can_sit() -> None:
    redacted, secrets = redact_plan_json(plan_with_secrets())
    text = json.dumps(redacted)
    for secret in (
        "S3CRET-pass-1",
        "OUTSECRET-9",
        "PLANNED-SECRET-2",
        "CHILD-SECRET-3",
        "PRIOR-SECRET-4",
    ):
        assert secret not in text
        assert secret in secrets
    assert "lf-db" in text and "alb.example.com" in text and "5432" in text  # the rest is kept
    assert text.count(REDACTED) >= 5


def test_redaction_does_not_change_the_input() -> None:
    plan = plan_with_secrets()
    before = json.dumps(plan, sort_keys=True)
    redact_plan_json(plan)
    assert json.dumps(plan, sort_keys=True) == before


def test_scrub_text_removes_longest_secrets_first() -> None:
    text = "token=abcdef123456 and abcdef id=abcdef"
    out = scrub_text(text, {"abcdef", "abcdef123456"})
    assert "abcdef" not in out and out.count(REDACTED) == 3


def test_scrub_text_ignores_empty_secrets() -> None:
    assert scrub_text("hello", {""}) == "hello"


def test_only_outputs_marked_not_sensitive_are_kept() -> None:
    outputs = {
        "alb_dns_name": {"sensitive": False, "type": "string", "value": "alb.example.com"},
        "secret_arn": {"sensitive": True, "type": "string", "value": "arn:secret"},
        "odd": {"value": "no marker"},
        "junk": "not a dict",
    }
    assert non_sensitive_outputs(outputs) == {"alb_dns_name": "alb.example.com"}


def test_resource_drift_is_redacted_like_resource_changes() -> None:
    plan = {
        "resource_drift": [
            {
                "address": "aws_db_instance.db",
                "change": {
                    "actions": ["update"],
                    "before": {"password": "old-secret-value"},
                    "after": {"password": "new-secret-value"},
                    "before_sensitive": {"password": True},
                    "after_sensitive": {"password": True},
                },
            }
        ]
    }
    redacted, secrets = redact_plan_json(plan)
    text = json.dumps(redacted)
    assert "old-secret-value" not in text and "new-secret-value" not in text
    assert secrets == {"old-secret-value", "new-secret-value"}
