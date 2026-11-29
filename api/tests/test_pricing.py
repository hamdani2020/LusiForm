"""Price selection, the Pricing API client, the cache (generation-pipeline tasks 5.2, 5.5)."""

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from app.estimate.pricing import (
    AmbiguousPrice,
    BotoPricingClient,
    MissingPrice,
    PriceNotFound,
    PricingUnavailable,
    filter_hash,
    select_price,
)
from tests.estimate_support import MemoryStore, StubPricingApi, make_prices

FILTERS = (("location", "US East (N. Virginia)"), ("usagetype", "USE1-LoadBalancerUsage"))


def product(*dimensions: tuple[str, str], sku: str = "SKU1") -> str:
    dims = {
        f"d{i}": {"unit": unit, "pricePerUnit": {"USD": usd}}
        for i, (unit, usd) in enumerate(dimensions)
    }
    return json.dumps(
        {"product": {"sku": sku}, "terms": {"OnDemand": {"t1": {"priceDimensions": dims}}}}
    )


# --- reading a response ---


def test_a_single_price_is_selected_with_its_unit_and_sku() -> None:
    got = select_price([product(("Hrs", "0.0225"))], "only")
    assert (got.unit_price_usd, got.unit, got.sku) == (Decimal("0.0225"), "Hrs", "SKU1")
    assert isinstance(got.unit_price_usd, Decimal)


def test_the_same_price_from_two_products_is_not_ambiguous() -> None:
    got = select_price([product(("Hrs", "0.1"), sku="A"), product(("Hrs", "0.1"), sku="B")], "only")
    assert got.unit_price_usd == Decimal("0.1")


def test_different_prices_are_ambiguous_for_a_single_price_item() -> None:
    with pytest.raises(AmbiguousPrice):
        select_price([product(("Hrs", "0.1")), product(("Hrs", "0.2"))], "only")


def test_a_tiered_item_takes_the_lowest_paid_tier_and_skips_the_free_one() -> None:
    tiers = product(("GB", "0.00"), ("GB", "0.09"), ("GB", "0.085"), ("GB", "0.07"))
    assert select_price([tiers], "lowest_paid").unit_price_usd == Decimal("0.07")


def test_zero_prices_do_not_count_and_nothing_found_is_an_error() -> None:
    with pytest.raises(PriceNotFound):
        select_price([product(("Hrs", "0.0"))], "only")
    with pytest.raises(PriceNotFound):
        select_price([], "only")


def test_prices_are_read_as_decimals_not_floats() -> None:
    assert select_price([product(("Hrs", "0.1"))], "only").unit_price_usd == Decimal("0.1")
    assert Decimal("0.1") + Decimal("0.2") == Decimal(
        "0.3"
    )  # a float would give 0.30000000000000004


def test_a_non_numeric_price_is_ignored_not_crashed_on() -> None:
    with pytest.raises(PriceNotFound):
        select_price([product(("Hrs", "free"))], "only")


def test_an_unknown_tier_rule_is_an_error() -> None:
    from app.estimate.pricing import PricingError

    with pytest.raises(PricingError):
        select_price([product(("Hrs", "0.1"))], "cheapest")


def test_filter_hash_ignores_order_and_changes_with_values() -> None:
    assert filter_hash(FILTERS) == filter_hash(tuple(reversed(FILTERS)))
    assert filter_hash(FILTERS) != filter_hash((FILTERS[0], ("usagetype", "other")))
    assert len(filter_hash(FILTERS)) == 64


# --- the boto client ---


class FakeBoto:
    def __init__(self, pages: list[Any] | Exception) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def get_products(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.pages, Exception):
            raise self.pages
        return self.pages.pop(0)


def test_the_client_sends_term_match_filters_and_follows_pages() -> None:
    boto = FakeBoto(
        [
            {"PriceList": [product(("Hrs", "0.1"))], "NextToken": "n1"},
            {"PriceList": [product(("Hrs", "0.1"), sku="B")]},
        ]
    )
    got = BotoPricingClient(boto).fetch("AWSELB", FILTERS, "only")
    assert got.unit_price_usd == Decimal("0.1")
    assert len(boto.calls) == 2
    assert boto.calls[0]["ServiceCode"] == "AWSELB"
    assert boto.calls[0]["Filters"] == [
        {"Type": "TERM_MATCH", "Field": "location", "Value": "US East (N. Virginia)"},
        {"Type": "TERM_MATCH", "Field": "usagetype", "Value": "USE1-LoadBalancerUsage"},
    ]
    assert boto.calls[1]["NextToken"] == "n1"


@pytest.mark.parametrize(
    "error",
    [
        EndpointConnectionError(endpoint_url="https://api.pricing"),
        ClientError({"Error": {"Code": "ThrottlingException"}}, "GetProducts"),
        ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetProducts"),
    ],
)
def test_service_errors_become_pricing_unavailable(error: Exception) -> None:
    with pytest.raises(PricingUnavailable):
        BotoPricingClient(FakeBoto(error)).fetch("AWSELB", FILTERS, "only")


# --- the cache ---


def get(service: Any, **kw: Any) -> Any:
    return service.price("us-east-1", "AWSELB", FILTERS, tier="only", item="the ALB", **kw)


def test_a_miss_calls_the_api_and_caches_the_price() -> None:
    service, api, store, clock = make_prices()
    price = get(service)
    assert price.unit_price_usd == Decimal("0.02")
    assert (price.stale, price.fetched_at) == (False, clock.now)
    assert len(api.calls) == 1
    assert len(store.rows) == 1


def test_a_cached_price_is_used_without_calling_the_api() -> None:
    service, api, _, clock = make_prices()
    get(service)
    clock.advance(timedelta(hours=23, minutes=59))
    again = get(service)
    assert len(api.calls) == 1
    assert (again.stale, again.unit_price_usd) == (False, Decimal("0.02"))


def test_an_expired_price_is_fetched_again() -> None:
    service, api, _, clock = make_prices()
    get(service)
    clock.advance(timedelta(hours=24, seconds=1))
    api.override["LoadBalancerUsage"] = "0.03"
    fresh = get(service)
    assert len(api.calls) == 2
    assert fresh.unit_price_usd == Decimal("0.03")
    assert fresh.fetched_at == clock.now


def test_prices_are_cached_per_region_service_and_filters() -> None:
    service, api, _, _ = make_prices()
    get(service)
    service.price("eu-west-1", "AWSELB", FILTERS, tier="only", item="x")
    service.price("us-east-1", "AWSELB", (*FILTERS, ("a", "b")), tier="only", item="x")
    assert len(api.calls) == 3


def test_when_the_api_is_down_an_expired_price_is_used_and_marked_stale() -> None:
    service, api, _, clock = make_prices()
    get(service)
    clock.advance(timedelta(days=3))
    api.down = True
    stale = get(service)
    assert stale.stale is True
    assert stale.unit_price_usd == Decimal("0.02")
    assert stale.age_seconds(clock.now) == 3 * 24 * 3600


def test_when_the_api_is_down_and_nothing_is_cached_the_item_is_named() -> None:
    service, api, _, _ = make_prices()
    api.down = True
    with pytest.raises(MissingPrice) as raised:
        get(service)
    assert raised.value.item == "the ALB"
    assert "the ALB" in str(raised.value)


def test_refresh_bypasses_the_ttl_and_replaces_the_cached_price() -> None:
    service, api, store, _ = make_prices()
    get(service)
    api.override["LoadBalancerUsage"] = "0.05"
    fresh = get(service, refresh=True)
    assert fresh.unit_price_usd == Decimal("0.05")
    assert len(api.calls) == 2
    assert next(iter(store.rows.values())).unit_price_usd == Decimal("0.05")


def test_refresh_does_not_fall_back_to_a_stale_price() -> None:
    service, api, _, _ = make_prices()
    get(service)
    api.down = True
    with pytest.raises(PricingUnavailable):
        get(service, refresh=True)


def test_a_failed_fetch_does_not_overwrite_the_cached_price() -> None:
    service, api, store, clock = make_prices()
    get(service)
    before = next(iter(store.rows.values())).fetched_at
    clock.advance(timedelta(days=2))
    api.down = True
    get(service)
    assert next(iter(store.rows.values())).fetched_at == before


def test_the_memory_store_matches_the_repository_shape() -> None:
    assert isinstance(MemoryStore().rows, dict)
    assert isinstance(StubPricingApi().calls, list)
