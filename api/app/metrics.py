"""Metrics as CloudWatch Embedded Metric Format log lines.

`emit` writes one structured log line in the Embedded Metric Format; CloudWatch turns it into a
metric without an agent or an API call, and locally it is just a log line. Dimensions are
low-cardinality labels (an outcome, a job type). Never put an identifier, a name or any intake
value in a dimension or a property.

Metrics in the generation pipeline (requirement 8.4):

- `GenerationJobDuration` (Milliseconds) and `GenerationJobs` with an `Outcome` dimension
  (`succeeded` or `failed`), so the failure rate is failed / total.
- `PricingApiCalls` (Count), with `Outcome` of `ok` or `error`.
- `PriceCacheLookups` (Count), with `Result` of `hit`, `miss`, `stale` or `refresh`, so the hit
  rate is hit / total.
"""

import time

from lusiform_common import get_logger

NAMESPACE = "Lusiform"
SERVICE = "lusiform-api"

_log = get_logger("metrics")


def emit(
    name: str,
    value: float = 1,
    *,
    unit: str = "Count",
    dimensions: dict[str, str] | None = None,
) -> None:
    """Record one metric data point."""
    dims = dict(dimensions or {})
    _log.info(
        "metric",
        _aws={
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [["Service", *dims]],
                    "Metrics": [{"Name": name, "Unit": unit}],
                }
            ],
        },
        Service=SERVICE,
        **dims,
        **{name: value},
    )


def timing_ms(started: float) -> float:
    """Milliseconds since `started` (a `time.perf_counter()` value)."""
    return (time.perf_counter() - started) * 1000


__all__ = ["emit", "timing_ms"]
