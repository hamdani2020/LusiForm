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

    # Cognito (used by auth in task 5). Not secrets.
    cognito_region: str | None = None
    cognito_user_pool_id: str | None = None
    cognito_app_client_id: str | None = None


@lru_cache
def get_settings() -> ApiSettings:
    return ApiSettings()
