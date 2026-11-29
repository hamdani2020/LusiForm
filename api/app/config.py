"""Typed API settings, loaded from the environment only.

No secret has a default here. Real values come from Secrets Manager in AWS or a
git-ignored `.env` locally (see `.env.example`).
"""

from functools import lru_cache

from lusiform_common import BaseAppSettings
from pydantic import Field, SecretStr

from app.enums import TemplateStatus

DEFAULT_SUPPORTED_REGIONS: tuple[str, ...] = ("us-east-1", "us-west-2", "eu-west-1")


class ApiSettings(BaseAppSettings):
    """Settings for the API service."""

    service_name: str = Field(default="lusiform-api", min_length=1)

    # Launch regions offered for projects and intake. One value, so changing the
    # list is a one-line change (to be confirmed before pilot).
    supported_regions: tuple[str, ...] = Field(default=DEFAULT_SUPPORTED_REGIONS, min_length=1)

    # Connection string is a secret (it embeds the password).
    database_url: SecretStr | None = None

    @property
    def allowed_template_statuses(self) -> tuple[TemplateStatus, ...]:
        """Template version statuses a new project version may use in this environment.

        Local development may use a draft template so work can proceed before the expert
        review publishes `1.0.0`. Staging and prod use published templates only, so a draft
        never reaches a pilot customer (intake-and-versions Requirement 4.3).
        """
        if self.environment == "local":
            return (TemplateStatus.PUBLISHED, TemplateStatus.DRAFT)
        return (TemplateStatus.PUBLISHED,)

    # Queues and the artifact bucket (generation pipeline). Give a URL, or a name to resolve.
    # With neither queue set, the background publisher and result consumer do not start.
    job_queue_url: str | None = None
    job_queue_name: str | None = None
    # The validator's own queue (it runs in a task with no internet, apart from the jobs queue).
    validation_queue_url: str | None = None
    validation_queue_name: str | None = None
    result_queue_url: str | None = None
    result_queue_name: str | None = None
    artifact_bucket: str | None = None
    # Where a browser reaches S3, for download links. Unset in AWS; set locally because the
    # API reaches LocalStack at a different address than the browser does.
    artifact_public_endpoint_url: str | None = None
    # Sandbox deployment. The plan and apply workers each have a queue and an IAM role; the
    # partner's trust policies name those roles. The state bucket holds Terraform state for
    # sandbox deployments (Lusiform's own bucket, not the partner's account).
    plan_queue_url: str | None = None
    plan_queue_name: str | None = None
    apply_queue_url: str | None = None
    apply_queue_name: str | None = None
    state_bucket: str | None = None
    plan_worker_role_arn: str | None = None
    apply_worker_role_arn: str | None = None
    # How recent a sign-in must be to open the one-time sandbox setup view, in seconds.
    step_up_seconds: int = Field(default=300, ge=30, le=3600)
    # How often the outbox publisher looks for new messages, and the result consumer's long poll.
    outbox_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    result_poll_wait_seconds: int = Field(default=10, ge=0, le=20)

    @property
    def background_enabled(self) -> bool:
        """Run the outbox publisher and result consumer: only when both queues are configured."""
        return bool(self.job_queue_url or self.job_queue_name) and bool(
            self.result_queue_url or self.result_queue_name
        )

    # Cognito (used by auth in task 5). Not secrets.
    cognito_region: str | None = None
    cognito_user_pool_id: str | None = None
    cognito_app_client_id: str | None = None


@lru_cache
def get_settings() -> ApiSettings:
    return ApiSettings()
