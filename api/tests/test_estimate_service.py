"""Computing an estimate from a graph (generation-pipeline tasks 5.1, 5.3, 5.5)."""

import copy
import re
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.estimate.assumptions import ASSUMPTION_FIELDS, Assumptions
from app.estimate.pricing import MissingPrice
from app.estimate.service import (
    BASIS,
    EstimateError,
    budget_use,
    compute_estimate,
    load_pricing_map,
)
from tests.estimate_support import ASSUMPTIONS, load_graph, make_prices


def lines(result) -> dict[tuple[str, str], Decimal]:  # type: ignore[no-untyped-def]
    return {(i.hint, i.terraform_resource): i.monthly_usd for i in result.items}


def test_a_two_zone_project_totals_what_the_formulas_and_prices_say() -> None:
    prices, _, _, _ = make_prices()
    result = compute_estimate(load_graph("az2"), ASSUMPTIONS, prices)

    # By hand, with the test prices: vCPU 58.4, memory 14.6, public IPv4 14.6, ALB 14.6,
    # LCU 0.8, data out 9.0, RDS instance 73.0, RDS storage 12.0, logs 1.4305..., two KMS keys 2.0.
    by_hint = {i.hint: i for i in result.items}
    assert by_hint["fargate_vcpu_hours"].monthly_usd == Decimal("58.4")
    assert by_hint["fargate_memory_gb_hours"].monthly_usd == Decimal("14.6")
    assert by_hint["public_ipv4_hours"].monthly_usd == Decimal("14.6")
    assert by_hint["alb_hours"].monthly_usd == Decimal("14.6")
    assert by_hint["alb_lcu_hours"].monthly_usd == Decimal("0.8")
    assert by_hint["data_transfer_out_gb"].monthly_usd == Decimal("9.0")
    assert by_hint["rds_instance_hours"].monthly_usd == Decimal("73.0")
    assert by_hint["rds_storage_gb_month"].monthly_usd == Decimal("12.0")
    assert by_hint["cloudwatch_logs_ingested_gb"].monthly_usd == Decimal("1.430511474609375")
    assert len(result.items) == 11  # the two KMS keys are separate lines
    assert result.monthly_total == Decimal("200.43")
    assert result.annual_total == Decimal("2405.16")


def test_every_figure_is_a_decimal_and_the_annual_total_is_twelve_times_the_monthly() -> None:
    prices, _, _, _ = make_prices()
    result = compute_estimate(load_graph("maximum"), ASSUMPTIONS, prices)
    assert isinstance(result.monthly_total, Decimal)
    assert result.annual_total == result.monthly_total * 12
    for item in result.items:
        assert isinstance(item.unit_price_usd, Decimal)
        assert isinstance(item.quantity, Decimal)
        assert isinstance(item.monthly_usd, Decimal)
    # No float anywhere in what gets stored.
    text = str(result.as_json())
    assert not re.search(r"\d[eE][-+]?\d", text), "scientific notation in a stored figure"
    assert all(isinstance(i["monthly_usd"], str) for i in result.as_json()["items"])


def test_each_line_names_service_resource_unit_price_quantity_and_cost() -> None:
    prices, _, _, _ = make_prices()
    first = compute_estimate(load_graph("az1"), ASSUMPTIONS, prices).as_json()["items"][0]
    assert set(first) == {
        "hint",
        "service",
        "terraform_resource",
        "billing_unit",
        "unit_price_usd",
        "quantity",
        "monthly_usd",
        "price_fetched_at",
        "price_stale",
    }
    assert first["terraform_resource"].startswith("module.")


def test_multi_az_prices_are_asked_for_only_with_two_zones() -> None:
    for graph_name, option in (("az1", "Single-AZ"), ("az2", "Multi-AZ")):
        prices, api, _, _ = make_prices()
        compute_estimate(load_graph(graph_name), ASSUMPTIONS, prices)
        rds = [c for c in api.calls if c[0] == "AmazonRDS"]
        assert len(rds) == 2  # instance and storage
        for _, filters in rds:
            assert ("deploymentOption", option) in filters
        instance = next(f for _, f in rds if ("productFamily", "Database Instance") in f)
        assert ("instanceType", "db.t3.small") in instance
        assert ("databaseEngine", "PostgreSQL") in instance


def test_the_region_picks_the_location_and_usage_prefix() -> None:
    prices, api, _, _ = make_prices()
    graph = load_graph("maximum")  # eu-west-1
    compute_estimate(graph, ASSUMPTIONS, prices)
    flat = [value for _, filters in api.calls for _, value in filters]
    assert "EU (Ireland)" in flat
    assert "EUW1-Fargate-vCPU-Hours:perCPU" in flat
    assert not any("USE1" in v or "N. Virginia" in v for v in flat)


def test_a_price_used_by_two_nodes_is_looked_up_once() -> None:
    prices, api, _, _ = make_prices()
    compute_estimate(load_graph("az2"), ASSUMPTIONS, prices)
    kms = [c for c in api.calls if c[0] == "awskms"]
    assert len(kms) == 1


def test_a_second_estimate_uses_the_cache_and_makes_no_api_calls() -> None:
    prices, api, _, _ = make_prices()
    compute_estimate(load_graph("az2"), ASSUMPTIONS, prices)
    calls = len(api.calls)
    other = ASSUMPTIONS.model_copy(update={"requests_per_month": 9_000_000})
    again = compute_estimate(load_graph("az2"), other, prices)
    assert len(api.calls) == calls
    assert again.monthly_total > Decimal("200.43")  # more requests, more log ingestion


def test_changing_assumptions_changes_only_the_lines_that_use_them() -> None:
    prices, _, _, _ = make_prices()
    graph = load_graph("az2")
    base = lines(compute_estimate(graph, ASSUMPTIONS, prices))
    more_transfer = lines(
        compute_estimate(
            graph, ASSUMPTIONS.model_copy(update={"data_transfer_out_gb": 300}), prices
        )
    )
    changed = {k for k in base if base[k] != more_transfer[k]}
    assert {h for h, _ in changed} == {"data_transfer_out_gb", "alb_lcu_hours"}


def test_a_missing_price_fails_the_whole_estimate_and_names_the_item() -> None:
    prices, api, _, _ = make_prices()
    api.down = True
    with pytest.raises(MissingPrice) as raised:
        compute_estimate(load_graph("az2"), ASSUMPTIONS, prices)
    assert "in us-east-1" in raised.value.item
    assert "module." in raised.value.item


def test_stale_prices_are_flagged_and_set_the_snapshot_time() -> None:
    prices, api, store, clock = make_prices()
    graph = load_graph("az1")
    compute_estimate(graph, ASSUMPTIONS, prices)
    clock.advance(timedelta(days=2))
    api.down = True
    result = compute_estimate(graph, ASSUMPTIONS, prices)
    assert result.stale_prices == len(result.items)
    assert result.price_snapshot_at == clock.now - timedelta(days=2)
    assert (
        result.monthly_total == compute_estimate(graph, ASSUMPTIONS, make_prices()[0]).monthly_total
    )


def test_the_snapshot_is_the_oldest_price_used() -> None:
    prices, _, store, clock = make_prices()
    graph = load_graph("az1")
    compute_estimate(graph, ASSUMPTIONS, prices)
    first = clock.now
    clock.advance(timedelta(hours=30))  # all expired; refetch only some via refresh? use all
    result = compute_estimate(graph, ASSUMPTIONS, prices)
    assert result.price_snapshot_at == clock.now
    assert first < result.price_snapshot_at


def test_a_region_without_a_price_map_entry_is_a_clear_error() -> None:
    prices, _, _, _ = make_prices()
    graph = copy.deepcopy(load_graph("az1"))
    graph["region"] = "ap-south-1"
    with pytest.raises(EstimateError, match="ap-south-1"):
        compute_estimate(graph, ASSUMPTIONS, prices)


def test_a_hint_without_a_definition_is_an_error_not_a_zero() -> None:
    prices, _, _, _ = make_prices()
    graph = copy.deepcopy(load_graph("az1"))
    graph["nodes"][0]["pricing"] = ["made_up_hint"]
    with pytest.raises(EstimateError, match="made_up_hint"):
        compute_estimate(graph, ASSUMPTIONS, prices)


def test_a_graph_with_nothing_billable_is_an_error() -> None:
    prices, _, _, _ = make_prices()
    graph = copy.deepcopy(load_graph("az1"))
    for node in graph["nodes"]:
        node["pricing"] = []
    with pytest.raises(EstimateError, match="nothing to price"):
        compute_estimate(graph, ASSUMPTIONS, prices)


def test_the_pricing_map_covers_every_hint_and_region_the_template_uses() -> None:
    mapping = load_pricing_map()
    for graph_name in ("az1", "az2", "maximum", "minimum", "default"):
        for node in load_graph(graph_name)["nodes"]:
            for hint in node["pricing"]:
                assert hint in mapping["hints"], hint
    assert set(mapping["regions"]) == {"us-east-1", "us-west-2", "eu-west-1"}
    for spec in mapping["hints"].values():
        assert spec["tier"] in {"only", "lowest_paid"}
        assert spec["filters"]


def test_the_basis_statement() -> None:
    for phrase in ("On-demand", "free tier", "taxes", "support plans", "credits"):
        assert phrase in BASIS


# --- budget ---


def test_budget_use_is_a_percentage_to_one_decimal() -> None:
    assert budget_use(Decimal("200.43"), Decimal("800")) == {
        "ceiling_usd": "800",
        "percent_used": "25.1",
        "over_budget": False,
    }
    assert budget_use(Decimal("900"), Decimal("800"))["over_budget"] is True
    assert budget_use(Decimal("800"), Decimal("800"))["percent_used"] == "100.0"
    assert budget_use(Decimal("800"), Decimal("800"))["over_budget"] is False


# --- assumptions ---


def test_assumptions_have_exactly_the_five_fields() -> None:
    assert set(Assumptions.model_fields) == set(ASSUMPTION_FIELDS)


@pytest.mark.parametrize(
    "overrides",
    [
        {"requests_per_month": -1},
        {"runtime_hours_per_month": 0},
        {"runtime_hours_per_month": 745},
        {"data_transfer_out_gb": 1_000_001},
        {"avg_log_bytes_per_request": 1_000_001},
        {"database_storage_gb": 100_001},
        {"requests_per_month": 1.5},
        {"requests_per_month": "many"},
    ],
)
def test_assumption_bounds(overrides: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        Assumptions(**{**ASSUMPTIONS.as_dict(), **overrides})


def test_unknown_or_missing_assumptions_are_refused() -> None:
    with pytest.raises(ValidationError):
        Assumptions(**{**ASSUMPTIONS.as_dict(), "free_text": "x"})
    values = ASSUMPTIONS.as_dict()
    values.pop("requests_per_month")
    with pytest.raises(ValidationError):
        Assumptions(**values)
