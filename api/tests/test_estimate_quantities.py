"""Quantity formulas (generation-pipeline task 5.1, 5.5)."""

from decimal import Decimal

import pytest

from app.estimate.assumptions import Assumptions
from app.estimate.quantities import (
    QUANTITIES,
    QuantityError,
    QuantityInput,
    alb_hours,
    alb_lcu_hours,
    cloudwatch_logs_ingested_gb,
    data_transfer_out_gb,
    fargate_memory_gb_hours,
    fargate_vcpu_hours,
    kms_key_months,
    parse_task_size,
    public_ipv4_hours,
    rds_instance_hours,
    rds_storage_gb_month,
)
from tests.estimate_support import ASSUMPTIONS

MODULES = {
    "compute": {"task_size": "0.5vcpu-1gb", "min_tasks": 3, "max_tasks": 8},
    "database": {"storage_gb": 100, "instance_class": "db.t3.small"},
}


def q(assumptions: Assumptions = ASSUMPTIONS, modules: dict | None = None) -> QuantityInput:  # type: ignore[type-arg]
    return QuantityInput({}, modules or MODULES, assumptions)


def assume(**overrides: int) -> Assumptions:
    return ASSUMPTIONS.model_copy(update=overrides)


@pytest.mark.parametrize(
    ("size", "vcpu", "gb"),
    [
        ("0.25vcpu-0.5gb", "0.25", "0.5"),
        ("0.5vcpu-1gb", "0.5", "1"),
        ("1vcpu-2gb", "1", "2"),
        ("2vcpu-4gb", "2", "4"),
    ],
)
def test_task_sizes_parse(size: str, vcpu: str, gb: str) -> None:
    assert parse_task_size(size) == (Decimal(vcpu), Decimal(gb))


@pytest.mark.parametrize("bad", ["", "big", "1vcpu", "1vcpu-2", "1vcpu-2gb; rm", "-1vcpu-2gb"])
def test_unknown_task_sizes_are_refused(bad: str) -> None:
    with pytest.raises(QuantityError):
        parse_task_size(bad)


def test_fargate_hours_are_size_times_tasks_times_hours() -> None:
    # 0.5 vCPU x 3 tasks x 730 h, and 1 GB x 3 x 730 h.
    assert fargate_vcpu_hours(q()) == Decimal("1095")
    assert fargate_memory_gb_hours(q()) == Decimal("2190")


def test_average_tasks_is_the_minimum_and_hours_follow_the_assumption() -> None:
    assert fargate_vcpu_hours(q(assume(runtime_hours_per_month=100))) == Decimal("150")
    modules = {**MODULES, "compute": {**MODULES["compute"], "min_tasks": 1}}
    assert fargate_vcpu_hours(q(modules=modules)) == Decimal("365")


def test_public_ipv4_hours_is_one_address_per_task() -> None:
    assert public_ipv4_hours(q()) == Decimal("2190")  # 3 tasks x 730 h


def test_alb_runs_for_the_runtime_hours() -> None:
    assert alb_hours(q()) == Decimal("730")
    assert alb_hours(q(assume(runtime_hours_per_month=200))) == Decimal("200")


def test_database_instance_is_always_on() -> None:
    assert rds_instance_hours(q(assume(runtime_hours_per_month=100))) == Decimal("730")


def test_database_storage_is_the_provisioned_size() -> None:
    assert rds_storage_gb_month(q()) == Decimal("100")
    assert rds_storage_gb_month(q(assume(database_storage_gb=5))) == Decimal("100")


def test_lcu_follows_whichever_dimension_is_larger() -> None:
    # 3M requests over 730 h is about 1.14 req/s: 0.046 LCU by connections.
    # 100 GB over 730 h is 0.137 GB/h: 0.137 LCU by bytes. Bytes win.
    lcu_hours = alb_lcu_hours(q())
    assert lcu_hours == Decimal(100) / Decimal(730) * Decimal(730)  # 100 LCU-hours
    # With no transfer, requests decide.
    by_requests = alb_lcu_hours(q(assume(data_transfer_out_gb=0)))
    expected = Decimal(3_000_000) / (Decimal(730) * 3600) / 25 * 730
    assert by_requests == expected


def test_lcu_is_zero_with_no_traffic() -> None:
    idle = assume(requests_per_month=0, data_transfer_out_gb=0)
    assert alb_lcu_hours(q(idle)) == 0


def test_log_ingestion_is_requests_times_bytes_in_gib() -> None:
    expected = Decimal(3_000_000) * 1024 / Decimal(1024**3)
    assert cloudwatch_logs_ingested_gb(q()) == expected
    assert cloudwatch_logs_ingested_gb(q(assume(avg_log_bytes_per_request=0))) == 0


def test_kms_and_data_transfer() -> None:
    assert kms_key_months(q()) == 1
    assert data_transfer_out_gb(q()) == Decimal(100)


def test_there_is_a_formula_for_every_pricing_hint_in_the_template() -> None:
    import json
    from pathlib import Path

    inventory = json.loads(
        (Path("/app/templates/startup/1.0.0/inventory.json")).read_text()
        if Path("/app/templates").exists()
        else '{"resources": []}'
    )
    hints = {p["hint"] for r in inventory["resources"] for p in r["pricing"]}
    if not hints:
        pytest.skip("templates/ is not mounted in this container")
    assert hints == set(QUANTITIES)


def test_arithmetic_stays_decimal() -> None:
    for formula in QUANTITIES.values():
        assert isinstance(formula(q()), Decimal)
