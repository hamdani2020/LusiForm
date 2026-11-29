"""Prices: the AWS Pricing API client, the 24-hour cache and the stale fallback.

`PriceService.price(...)` returns the on-demand USD price for a pricing hint:

1. A cached price younger than the TTL is used without calling the Pricing API.
2. Otherwise the API is called and the price cached.
3. If the API fails (or finds nothing) and a cached price exists, the stale price is returned
   with its age, so the estimate can say how old it is.
4. If the API fails and nothing is cached, `MissingPrice` names the item. The estimate fails
   rather than show a partial total.

"Refresh prices" bypasses the TTL (`refresh=True`) and does not fall back: asking for fresh
prices and silently getting old ones would be wrong.

Money is `Decimal` all the way; nothing is converted to float.
"""

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from lusiform_common import get_logger

from app import metrics

log = get_logger("api.pricing")

CACHE_TTL = timedelta(hours=24)
# The Pricing API is served from a few regions only; it prices every region from there.
PRICING_API_REGION = "us-east-1"
Filter = tuple[str, str]


class PricingError(Exception):
    """The price could not be obtained (service down, throttled, not found, ambiguous)."""


class PricingUnavailable(PricingError):  # noqa: N818 - domain name
    """The Pricing API could not be reached or refused the call."""


class PriceNotFound(PricingError):  # noqa: N818 - domain name
    """No on-demand price matched the filters."""


class AmbiguousPrice(PricingError):  # noqa: N818 - domain name
    """More than one different price matched; the filters are not specific enough."""


class MissingPrice(Exception):  # noqa: N818 - domain name
    """No price is available and none is cached. `item` names what is missing."""

    def __init__(self, item: str) -> None:
        super().__init__(f"No price is available for {item}.")
        self.item = item


@dataclass(frozen=True, slots=True)
class FetchedPrice:
    unit_price_usd: Decimal
    unit: str
    sku: str | None


@dataclass(frozen=True, slots=True)
class Price:
    unit_price_usd: Decimal
    unit: str
    sku: str | None
    fetched_at: datetime
    stale: bool

    def age_seconds(self, now: datetime) -> int:
        return max(0, int((now - self.fetched_at).total_seconds()))


class PricingClient(Protocol):
    def fetch(self, service_code: str, filters: Sequence[Filter], tier: str) -> FetchedPrice: ...


def filter_hash(filters: Iterable[Filter]) -> str:
    """SHA-256 of the canonical filter set: order of the filters does not matter."""
    canonical = json.dumps(sorted([list(f) for f in filters]), separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- reading a Pricing API response ---------------------------------------------------------


def _on_demand_prices(product: Mapping[str, Any]) -> list[tuple[Decimal, str, Mapping[str, Any]]]:
    out: list[tuple[Decimal, str, Mapping[str, Any]]] = []
    for term in product.get("terms", {}).get("OnDemand", {}).values():
        for dimension in term.get("priceDimensions", {}).values():
            usd = dimension.get("pricePerUnit", {}).get("USD")
            if usd is None:
                continue
            try:
                out.append((Decimal(usd), str(dimension.get("unit", "")), dimension))
            except InvalidOperation:
                continue
    return out


def select_price(price_list: Iterable[str | Mapping[str, Any]], tier: str) -> FetchedPrice:
    """Pick the on-demand USD price from the products a query returned.

    `tier == "only"`: every matching product must agree on one non-zero price.
    `tier == "lowest_paid"`: take the lowest non-zero price (the first paid tier of a tiered
    product such as data transfer or log ingestion).
    """
    found: list[tuple[Decimal, str, str | None]] = []
    for item in price_list:
        product = json.loads(item) if isinstance(item, str) else item
        sku = product.get("product", {}).get("sku")
        for price, unit, _dimension in _on_demand_prices(product):
            if price > 0:
                found.append((price, unit, sku))
    if not found:
        raise PriceNotFound("no non-zero on-demand price matched")
    lowest = min(price for price, _, _ in found)
    if tier == "only":
        distinct = {(price, unit) for price, unit, _ in found}
        if len(distinct) != 1:
            raise AmbiguousPrice("the filters matched more than one price")
    elif tier != "lowest_paid":
        raise PricingError(f"unknown price tier {tier!r}")
    for price, unit, sku in found:
        if price == lowest:
            return FetchedPrice(price, unit, sku)
    raise PriceNotFound("no price")  # pragma: no cover - unreachable


class BotoPricingClient:
    """`pricing.get_products` through boto3. The API task role allows `pricing:GetProducts` only."""

    def __init__(self, client: Any | None = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("pricing", region_name=PRICING_API_REGION)
        self._client = client

    def fetch(self, service_code: str, filters: Sequence[Filter], tier: str) -> FetchedPrice:
        from botocore.exceptions import BotoCoreError, ClientError

        query = [{"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in filters]
        price_list: list[str] = []
        token: str | None = None
        try:
            for _ in range(10):  # a bounded number of pages
                args: dict[str, Any] = {
                    "ServiceCode": service_code,
                    "Filters": query,
                    "MaxResults": 100,
                }
                if token:
                    args["NextToken"] = token
                page = self._client.get_products(**args)
                price_list.extend(page.get("PriceList", []))
                token = page.get("NextToken")
                if not token:
                    break
        except (BotoCoreError, ClientError) as exc:
            raise PricingUnavailable(type(exc).__name__) from exc
        return select_price(price_list, tier)


# --- the cache --------------------------------------------------------------------------------


class PriceStore(Protocol):
    """The slice of `PriceCacheRepository` the service needs."""

    def get(self, region: str, service_code: str, filter_hash: str) -> Any: ...
    def put(
        self,
        region: str,
        service_code: str,
        filter_hash: str,
        *,
        unit_price_usd: Decimal,
        unit: str,
        raw_sku: str | None,
        fetched_at: datetime,
    ) -> None: ...


class PriceService:
    def __init__(
        self,
        store: PriceStore,
        client: PricingClient,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl: timedelta = CACHE_TTL,
    ) -> None:
        self._store = store
        self._client = client
        self._now = now
        self._ttl = ttl

    def price(
        self,
        region: str,
        service_code: str,
        filters: Sequence[Filter],
        *,
        tier: str,
        item: str,
        refresh: bool = False,
    ) -> Price:
        key = filter_hash(filters)
        cached = self._store.get(region, service_code, key)
        now = self._now()

        if cached is not None and not refresh and now - cached.fetched_at < self._ttl:
            metrics.emit("PriceCacheLookups", dimensions={"Result": "hit"})
            return Price(
                cached.unit_price_usd, cached.unit, cached.raw_sku, cached.fetched_at, False
            )

        metrics.emit(
            "PriceCacheLookups",
            dimensions={"Result": "refresh" if refresh else ("stale" if cached else "miss")},
        )
        try:
            fetched = self._client.fetch(service_code, filters, tier)
        except PricingError as exc:
            metrics.emit("PricingApiCalls", dimensions={"Outcome": "error"})
            log.warning("pricing lookup failed", item=item, error=type(exc).__name__)
            if cached is not None and not refresh:
                return Price(
                    cached.unit_price_usd, cached.unit, cached.raw_sku, cached.fetched_at, True
                )
            if refresh:
                raise
            raise MissingPrice(item) from exc
        metrics.emit("PricingApiCalls", dimensions={"Outcome": "ok"})
        self._store.put(
            region,
            service_code,
            key,
            unit_price_usd=fetched.unit_price_usd,
            unit=fetched.unit,
            raw_sku=fetched.sku,
            fetched_at=now,
        )
        return Price(fetched.unit_price_usd, fetched.unit, fetched.sku, now, False)
