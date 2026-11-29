"""Quantity formulas: how much of each billable unit a graph node uses in a month.

Plain functions of the node's attributes, the template parameters and the assumptions, so
each can be tested alone and tuned against pilot baselines (NFR 3). All arithmetic is `Decimal`.

Fargate and the load balancer bill for `runtime_hours_per_month`; the database is always on,
so it bills 730 hours. Average running tasks is `min_tasks` (design open question 3).
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.estimate.assumptions import Assumptions

HOURS_PER_MONTH = Decimal(730)  # the always-on database
_GIB = Decimal(1024) ** 3
_TASK_SIZE = re.compile(r"^(\d+(?:\.\d+)?)vcpu-(\d+(?:\.\d+)?)gb$")
# One LCU covers 25 new connections a second, or 1 GB an hour to EC2/IP targets. Active
# connections and rule evaluations are not modelled: for a startup workload the first two
# dominate. Each request is counted as a new connection, the safe (higher) reading.
_NEW_CONNECTIONS_PER_LCU = Decimal(25)
_GB_PER_HOUR_PER_LCU = Decimal(1)


class QuantityError(ValueError):
    """A node's attributes do not allow a quantity (a template/graph mismatch)."""


@dataclass(frozen=True, slots=True)
class QuantityInput:
    attributes: Mapping[str, Any]  # the node's attributes
    modules: Mapping[str, Mapping[str, Any]]  # the graph's module inputs
    assumptions: Assumptions

    @property
    def hours(self) -> Decimal:
        return Decimal(self.assumptions.runtime_hours_per_month)

    @property
    def average_tasks(self) -> Decimal:
        return Decimal(int(self.modules["compute"]["min_tasks"]))


def parse_task_size(task_size: str) -> tuple[Decimal, Decimal]:
    """`"0.5vcpu-1gb"` -> (0.5 vCPU, 1 GB)."""
    match = _TASK_SIZE.fullmatch(task_size)
    if match is None:
        raise QuantityError(f"unknown task size {task_size!r}")
    return Decimal(match.group(1)), Decimal(match.group(2))


def fargate_vcpu_hours(q: QuantityInput) -> Decimal:
    vcpu, _ = parse_task_size(str(q.modules["compute"]["task_size"]))
    return vcpu * q.average_tasks * q.hours


def fargate_memory_gb_hours(q: QuantityInput) -> Decimal:
    _, gb = parse_task_size(str(q.modules["compute"]["task_size"]))
    return gb * q.average_tasks * q.hours


def public_ipv4_hours(q: QuantityInput) -> Decimal:
    # Tasks run in public subnets with a public address each. The load balancer's own
    # addresses are not in the template inventory's hints and are not counted.
    return q.average_tasks * q.hours


def alb_hours(q: QuantityInput) -> Decimal:
    return q.hours


def alb_lcu_hours(q: QuantityInput) -> Decimal:
    seconds = q.hours * 3600
    requests_per_second = Decimal(q.assumptions.requests_per_month) / seconds
    gb_per_hour = Decimal(q.assumptions.data_transfer_out_gb) / q.hours
    lcu = max(
        requests_per_second / _NEW_CONNECTIONS_PER_LCU,
        gb_per_hour / _GB_PER_HOUR_PER_LCU,
    )
    return lcu * q.hours


def rds_instance_hours(q: QuantityInput) -> Decimal:
    return HOURS_PER_MONTH


def rds_storage_gb_month(q: QuantityInput) -> Decimal:
    return Decimal(int(q.modules["database"]["storage_gb"]))


def cloudwatch_logs_ingested_gb(q: QuantityInput) -> Decimal:
    return (
        Decimal(q.assumptions.requests_per_month)
        * Decimal(q.assumptions.avg_log_bytes_per_request)
        / _GIB
    )


def kms_key_months(q: QuantityInput) -> Decimal:
    return Decimal(1)  # one key per node; each KMS node is its own line


def data_transfer_out_gb(q: QuantityInput) -> Decimal:
    return Decimal(q.assumptions.data_transfer_out_gb)


QUANTITIES: dict[str, Callable[[QuantityInput], Decimal]] = {
    "fargate_vcpu_hours": fargate_vcpu_hours,
    "fargate_memory_gb_hours": fargate_memory_gb_hours,
    "public_ipv4_hours": public_ipv4_hours,
    "alb_hours": alb_hours,
    "alb_lcu_hours": alb_lcu_hours,
    "rds_instance_hours": rds_instance_hours,
    "rds_storage_gb_month": rds_storage_gb_month,
    "cloudwatch_logs_ingested_gb": cloudwatch_logs_ingested_gb,
    "kms_key_months": kms_key_months,
    "data_transfer_out_gb": data_transfer_out_gb,
}
