"""All ORM models. Import this package to register every table on `Base.metadata`."""

from app.data.models.base import Base
from app.data.models.generation import AssumptionDefault, OutboxMessage, PriceCacheEntry
from app.data.models.idempotency import IdempotencyKey
from app.data.models.sandbox import (
    ArchitectureGraph,
    AuditEvent,
    Deployment,
    DeploymentPlan,
    DiagramArtifact,
    LiveResourceReport,
    PlanApproval,
    SandboxAccount,
)
from app.data.models.tenant import (
    IntakeDraft,
    Partner,
    PartnerSetting,
    Project,
    User,
    UserRole,
)
from app.data.models.versions import (
    Artifact,
    AssumptionSet,
    Estimate,
    GenerationJob,
    ProjectVersion,
    TemplateVersion,
    ValidationFinding,
    ValidationRun,
)

__all__ = [
    "AssumptionDefault",
    "ArchitectureGraph",
    "Artifact",
    "AssumptionSet",
    "AuditEvent",
    "Base",
    "Deployment",
    "DeploymentPlan",
    "DiagramArtifact",
    "Estimate",
    "GenerationJob",
    "IdempotencyKey",
    "IntakeDraft",
    "LiveResourceReport",
    "OutboxMessage",
    "Partner",
    "PartnerSetting",
    "PlanApproval",
    "PriceCacheEntry",
    "Project",
    "ProjectVersion",
    "SandboxAccount",
    "TemplateVersion",
    "User",
    "UserRole",
    "ValidationFinding",
    "ValidationRun",
]
