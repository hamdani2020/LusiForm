"""The only place a database session is created.

Handlers never receive a raw session. They open a unit of work with a
`RequestContext` and get repositories bound to it; the transaction commits on
success and rolls back on error. The engine and session factory are private.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import ApiSettings
from app.context import SYSTEM_USER_ID, RequestContext
from app.data.bootstrap import BootstrapResult, bootstrap_platform_operator
from app.data.diagrams import DiagramArtifactRepository
from app.data.estimates import (
    AssumptionDefaultsRepository,
    AssumptionSetRepository,
    EstimateRepository,
    PriceCacheRepository,
)
from app.data.generation import (
    ArchitectureGraphRepository,
    ArtifactRepository,
    GenerationJobRepository,
    OutboxRepository,
    SystemRepositories,
)
from app.data.identity import Identity, resolve_identity
from app.data.repositories import (
    AuditEventRepository,
    CurrentPartnerRepository,
    IdempotencyCleanupRepository,
    IdempotencyKeyRepository,
    IntakeDraftRepository,
    OperatorAuditRepository,
    PartnerRepository,
    ProjectRepository,
    ProjectVersionRepository,
    StatusFactsRepository,
    TemplateCatalogRepository,
    TemplateVersionRepository,
    UserRepository,
    UserRoleRepository,
)
from app.data.sandbox import (
    DeploymentPlanRepository,
    DeploymentRepository,
    LiveReportRepository,
    PartnerSettingsRepository,
    PlanApprovalRepository,
    SandboxAccountRepository,
)
from app.data.validation import ValidationFindingRepository, ValidationRunRepository


class TenantRepositories:
    """Repositories scoped to the caller's partner. Holds the session privately."""

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self.users = UserRepository(ctx, session)
        self.user_roles = UserRoleRepository(ctx, session)
        self.projects = ProjectRepository(ctx, session)
        self.intake_drafts = IntakeDraftRepository(ctx, session)
        self.project_versions = ProjectVersionRepository(ctx, session)
        self.templates = TemplateCatalogRepository(ctx, session)
        self.status_facts = StatusFactsRepository(ctx, session)
        self.generation_jobs = GenerationJobRepository(ctx, session)
        self.outbox = OutboxRepository(ctx, session)
        self.architecture_graphs = ArchitectureGraphRepository(ctx, session)
        self.artifacts = ArtifactRepository(ctx, session)
        self.diagrams = DiagramArtifactRepository(ctx, session)
        self.validation_runs = ValidationRunRepository(ctx, session)
        self.validation_findings = ValidationFindingRepository(ctx, session)
        self.sandbox_accounts = SandboxAccountRepository(ctx, session)
        self.partner_settings = PartnerSettingsRepository(ctx, session)
        self.plans = DeploymentPlanRepository(ctx, session)
        self.approvals = PlanApprovalRepository(ctx, session)
        self.deployments = DeploymentRepository(ctx, session)
        self.live_reports = LiveReportRepository(ctx, session)
        self.assumption_sets = AssumptionSetRepository(ctx, session)
        self.estimates = EstimateRepository(ctx, session)
        self.assumption_defaults = AssumptionDefaultsRepository(ctx, session)
        self.price_cache = PriceCacheRepository(ctx, session)
        self.audit_events = AuditEventRepository(ctx, session)
        self.idempotency_keys = IdempotencyKeyRepository(ctx, session)
        self.partner = CurrentPartnerRepository(ctx, session)


class OperatorRepositories:
    """Cross-partner repositories. Construction fails unless the caller is a platform operator."""

    def __init__(self, ctx: RequestContext, session: Session) -> None:
        self.partners = PartnerRepository(ctx, session)
        self.template_versions = TemplateVersionRepository(ctx, session)
        self.audit = OperatorAuditRepository(ctx, session)
        self.idempotency_cleanup = IdempotencyCleanupRepository(ctx, session)


class Database:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def from_settings(cls, settings: ApiSettings) -> "Database":
        if settings.database_url is None:
            raise RuntimeError("DATABASE_URL is not set")
        return cls(create_engine(settings.database_url.get_secret_value(), pool_pre_ping=True))

    @contextmanager
    def tenant(self, ctx: RequestContext) -> Iterator[TenantRepositories]:
        with self._sessions() as session, session.begin():
            yield TenantRepositories(ctx, session)

    @contextmanager
    def system(self) -> Iterator[SystemRepositories]:
        """Cross-partner access for background components (outbox publisher, result consumer).

        Never used by a route: there is no user behind it. A test fails if a router calls it.
        """
        with self._sessions() as session, session.begin():
            yield SystemRepositories(session)

    @contextmanager
    def system_tenant(self, partner_id: uuid.UUID) -> Iterator[TenantRepositories]:
        """Ordinary tenant repositories for one partner, with no user (audit actor is empty).

        `partner_id` must come from the database (for example `JobDirectoryRepository`),
        never from a queue message.
        """
        ctx = RequestContext(
            user_id=SYSTEM_USER_ID,
            partner_id=partner_id,
            roles=frozenset(),
            request_id="system",
            system=True,
        )
        with self._sessions() as session, session.begin():
            yield TenantRepositories(ctx, session)

    @contextmanager
    def operator(self, ctx: RequestContext) -> Iterator[OperatorRepositories]:
        with self._sessions() as session, session.begin():
            yield OperatorRepositories(ctx, session)

    def resolve_identity(self, cognito_sub: str) -> Identity | None:
        """Look up the caller by verified Cognito subject (pre-context; see identity.py)."""
        with self._sessions() as session:
            return resolve_identity(session, cognito_sub)

    def bootstrap_platform_operator(
        self,
        *,
        partner_name: str,
        email: str,
        cognito_sub: str,
        display_name: str | None = None,
    ) -> BootstrapResult:
        """One-time creation of the first platform operator (see bootstrap.py)."""
        return bootstrap_platform_operator(
            self._engine,
            partner_name=partner_name,
            email=email,
            cognito_sub=cognito_sub,
            display_name=display_name,
        )

    def dispose(self) -> None:
        self._engine.dispose()
