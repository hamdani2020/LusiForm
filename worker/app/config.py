"""Worker settings, from the environment only (shared base in lusiform_common).

The worker's boundary (security.md): it may read and write the artifact bucket and the job
queue, nothing else. It has no database setting on purpose; job data arrives in the
message payload. AWS credentials come from the ECS task role (or LocalStack's dummy
credentials in local dev), never from these settings.
"""

from pathlib import Path
from typing import Literal

from lusiform_common import BaseAppSettings
from pydantic import Field, model_validator


class WorkerSettings(BaseAppSettings):
    service_name: str = Field(default="lusiform-worker", min_length=1)

    # The job queue: give the URL, or the name and let the worker resolve it.
    job_queue_url: str | None = None
    job_queue_name: str | None = None

    # The results queue (worker -> API): the worker's only way to report back. URL or name.
    result_queue_url: str | None = None
    result_queue_name: str | None = None

    # Artifact bucket the job handlers write to. Not used by the loop itself.
    artifact_bucket: str | None = None

    # Template versions bundled with the image (`<dir>/<template>/<version>/`). The worker
    # never fetches a template over the network.
    templates_dir: Path = Path("/app/templates")

    # Generation retries: a transient failure is retried up to `max_attempts` deliveries in
    # all, waiting `retry_backoff_seconds`, then twice that, and so on, between them.
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_backoff_seconds: int = Field(default=30, ge=0, le=600)

    # Which jobs this process runs. `generation` renders and packages; `validator` runs the four
    # validators, in an image and a task with no internet access.
    worker_role: Literal["generation", "validator", "plan", "apply"] = "generation"

    # Sandbox workers (`plan` and `apply` roles): the bucket holding Terraform state, and how long
    # one Terraform command may run before it is stopped.
    state_bucket: str | None = None
    terraform_timeout_seconds: float = Field(default=3000.0, gt=0, le=3600)

    # Validator time limits, in seconds. A tool that overruns is killed and reported `errored`,
    # which blocks export (fail closed). Together they keep a standard project under 40 s.
    fmt_timeout_seconds: float = Field(default=10.0, gt=0, le=300)
    validate_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    tflint_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    checkov_timeout_seconds: float = Field(default=30.0, gt=0, le=300)

    # Long polling: SQS holds the request open up to this many seconds (max 20).
    poll_wait_seconds: int = Field(default=20, ge=0, le=20)
    max_messages: int = Field(default=1, ge=1, le=10)
    # Delay before polling again after a queue error.
    error_backoff_seconds: float = Field(default=5.0, gt=0, le=300)

    @model_validator(mode="after")
    def _queue_is_set(self) -> "WorkerSettings":
        if not (self.job_queue_url or self.job_queue_name):
            raise ValueError("set JOB_QUEUE_URL or JOB_QUEUE_NAME")
        return self
