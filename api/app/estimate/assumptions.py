"""Estimate assumptions: the usage figures behind an estimate.

Five numbers, all required and bounded. They are stored per version (`assumption_sets`) and
copied from the partner's default, else the platform default, when a version's first set is
made. An edit is a whole new set (and a new estimate); the version's Terraform is untouched.
"""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

ASSUMPTION_FIELDS = (
    "requests_per_month",
    "database_storage_gb",
    "data_transfer_out_gb",
    "runtime_hours_per_month",
    "avg_log_bytes_per_request",
)

# Hours in the longest month. Compute and the load balancer run at most this long.
MAX_RUNTIME_HOURS = 744


class Assumptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Requests the workload serves in a month.
    requests_per_month: Annotated[int, Field(ge=0, le=100_000_000_000)]
    # Expected size of the data in the database. Recorded for the customer conversation; the
    # RDS storage line bills the provisioned size chosen on the Architecture stage.
    database_storage_gb: Annotated[int, Field(ge=0, le=100_000)]
    # Data sent from the load balancer to the internet in a month.
    data_transfer_out_gb: Annotated[int, Field(ge=0, le=1_000_000)]
    # Hours a month the tasks and the load balancer run.
    runtime_hours_per_month: Annotated[int, Field(ge=1, le=MAX_RUNTIME_HOURS)]
    # Average bytes of log written per request.
    avg_log_bytes_per_request: Annotated[int, Field(ge=0, le=1_000_000)]

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()


LABELS: dict[str, str] = {
    "requests_per_month": "Requests per month",
    "database_storage_gb": "Database data size (GB)",
    "data_transfer_out_gb": "Data transfer out per month (GB)",
    "runtime_hours_per_month": "Runtime hours per month",
    "avg_log_bytes_per_request": "Average log size per request (bytes)",
}
