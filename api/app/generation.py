"""Generation jobs: enqueue a job for a version through the transactional outbox.

`enqueue_generation` runs inside the same database transaction that creates the version (or
requests a new job). It inserts the job row (`queued`) and an outbox row holding the job
message, so a crash after commit never loses a job. The outbox publisher (`app/outbox.py`)
sends the message to SQS afterwards.

The message is `lusiform_common.messages.GenerateJob`: identifiers, the template version, the
region, the parameter values and the display names for the README. It has no field for intake
notes, so notes cannot reach the queue.
"""

import json
from typing import Any

from lusiform_common.messages import JOBS_QUEUE, Display, GenerateJob

from app.audit import record
from app.context import RequestContext
from app.data.database import TenantRepositories


def enqueue_generation(
    repos: TenantRepositories,
    ctx: RequestContext,
    *,
    project: Any,
    version: Any,
    template: Any,
    job: Any = None,
) -> Any:
    """Create a queued job and its outbox message. `project`, `version` and `template` are the
    repository rows (`Project`, `ProjectVersion`, `TemplateVersion`). Pass `job` when the caller
    already created the queued row (the generate endpoint does, under a lock). Returns the job."""
    if job is None:
        job = repos.generation_jobs.create(version.id)
    message = GenerateJob(
        job_id=job.id,
        partner_id=ctx.partner_id,
        project_id=project.id,
        version_id=version.id,
        version_number=version.number,
        template=template.template_id,
        template_version=template.version,
        region=project.region,
        parameters=version.parameters_json,
        display=Display(project_name=project.name, customer_name=project.customer_name),
    )
    repos.outbox.add_message(JOBS_QUEUE, json.loads(message.model_dump_json()))
    record(
        repos,
        "generation.requested",
        "generation_job",
        target_id=job.id,
        after={"version_id": str(version.id), "version_number": version.number},
    )
    return job
