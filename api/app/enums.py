"""Value sets shared by the data layer and the API. No ORM imports here."""

from enum import StrEnum


class Role(StrEnum):
    PARTNER_ADMIN = "partner_admin"
    CONSULTANT = "consultant"
    PLATFORM_OPERATOR = "platform_operator"


class PartnerStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


class UserStatus(StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    DEACTIVATED = "deactivated"


class TemplateStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    RETIRED = "retired"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobKind(StrEnum):
    """What a `generation_jobs` row does. All pipeline work shares one job table."""

    GENERATE = "generate"
    VALIDATE = "validate"
    PACKAGE = "package"
    DIAGRAM = "diagram"


class RunStatus(StrEnum):
    """Result of one validator: `errored` means it timed out or crashed (the gate fails closed)."""

    PASSED = "passed"
    FAILED = "failed"
    ERRORED = "errored"


class Severity(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class SandboxStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"
    DISABLED = "disabled"


class CheckStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"


class DeploymentAction(StrEnum):
    APPLY = "apply"
    DESTROY = "destroy"


class PlanStatus(StrEnum):
    """`queued -> ready | failed`; `ready -> stale | superseded`. A plan's approval is a separate
    row, so `approved` is kept for the schema but not used to mean "has an approval"."""

    QUEUED = "queued"
    READY = "ready"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    FAILED = "failed"
    STALE = "stale"


class RoleStatus(StrEnum):
    """Trust check of one of the two sandbox roles."""

    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"


class ApprovalPolicy(StrEnum):
    ANY_CONSULTANT = "any_consultant"
    PARTNER_ADMIN = "partner_admin"
