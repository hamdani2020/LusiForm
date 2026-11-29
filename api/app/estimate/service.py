"""The estimate service: from an architecture graph, assumptions and prices to line items.

`compute_estimate` is a pure function of its inputs plus a `PriceService`: the graph's nodes list
their pricing hints, `pricing_map.json` says which Pricing API price each hint needs, and
`quantities.py` says how much of it a month uses. Money is `Decimal`; the only rounding is the
monthly total to cents, and the annual total is exactly twelve times that.

Every figure the UI shows comes from here (requirement 5.8); no model-generated text is used.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.estimate.assumptions import Assumptions
from app.estimate.pricing import Price, PriceService
from app.estimate.quantities import QUANTITIES, QuantityError, QuantityInput

PRICING_MAP_PATH = Path(__file__).with_name("pricing_map.json")
SCHEMA = "lusiform.estimate/1"
_CENT = Decimal("0.01")
_PRECISION = Decimal("0.0000000001")  # ten places keeps tiny unit prices exact

BASIS = (
    "On-demand prices from the AWS Pricing API for the project's region, in US dollars. "
    "Excludes the free tier, taxes, support plans and credits. Data transfer and log ingestion "
    "use the first paid price tier."
)


class EstimateError(Exception):
    """The estimate cannot be computed from this graph. The message is safe to show."""


@dataclass(frozen=True, slots=True)
class LineItem:
    hint: str
    service: str
    terraform_resource: str
    billing_unit: str
    unit_price_usd: Decimal
    quantity: Decimal
    monthly_usd: Decimal
    price_fetched_at: datetime
    price_stale: bool

    def as_json(self) -> dict[str, Any]:
        return {
            "hint": self.hint,
            "service": self.service,
            "terraform_resource": self.terraform_resource,
            "billing_unit": self.billing_unit,
            "unit_price_usd": _text(self.unit_price_usd),
            "quantity": _text(self.quantity),
            "monthly_usd": _text(self.monthly_usd),
            "price_fetched_at": self.price_fetched_at.isoformat(),
            "price_stale": self.price_stale,
        }


@dataclass(frozen=True, slots=True)
class EstimateResult:
    region: str
    assumptions: Assumptions
    items: list[LineItem]
    monthly_total: Decimal  # rounded to cents
    annual_total: Decimal  # twelve times the monthly total
    price_snapshot_at: datetime  # the oldest price used

    @property
    def stale_prices(self) -> int:
        return sum(1 for i in self.items if i.price_stale)

    def as_json(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "region": self.region,
            "assumptions": self.assumptions.as_dict(),
            "items": [i.as_json() for i in self.items],
            "basis": BASIS,
        }


def _text(value: Decimal) -> str:
    return format(value.quantize(_PRECISION, rounding=ROUND_HALF_UP), "f")


@lru_cache
def load_pricing_map() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(PRICING_MAP_PATH.read_text())
    return loaded


def _placeholders(region: str, attributes: Mapping[str, Any]) -> dict[str, str]:
    region_info = load_pricing_map()["regions"].get(region)
    if region_info is None:
        raise EstimateError(f"Estimates are not available for the region {region}.")
    values = {"location": region_info["location"], "prefix": region_info["usage_prefix"]}
    if "instance_class" in attributes:
        values["instance_class"] = str(attributes["instance_class"])
    if "multi_az" in attributes:
        values["deployment_option"] = "Multi-AZ" if attributes["multi_az"] else "Single-AZ"
    return values


def compute_estimate(
    graph: Mapping[str, Any],
    assumptions: Assumptions,
    prices: PriceService,
    *,
    refresh: bool = False,
) -> EstimateResult:
    """Price every billable hint of every node in the graph. Raises `MissingPrice` (from the
    price service) when a price is neither available nor cached: no partial total."""
    pricing_map = load_pricing_map()["hints"]
    region = str(graph["region"])
    modules = graph["modules"]
    items: list[LineItem] = []
    # A price is looked up once per distinct (hint, filter values), however many nodes use it.
    looked_up: dict[tuple[str, tuple[tuple[str, str], ...]], Price] = {}

    for node in graph["nodes"]:
        attributes = node.get("attributes", {})
        for hint in node.get("pricing", []):
            spec = pricing_map.get(hint)
            formula = QUANTITIES.get(hint)
            if spec is None or formula is None:
                raise EstimateError(f"The estimate has no price definition for '{hint}'.")
            fill = _placeholders(region, attributes)
            try:
                filters = tuple((f, v.format_map(fill)) for f, v in spec["filters"])
            except KeyError as exc:
                raise EstimateError(f"The price for '{hint}' needs {exc} from the graph.") from exc
            item_name = f"{spec['service']}, {spec['billing_unit']}, for {node['tf_address']}"
            key = (hint, filters)
            if key not in looked_up:
                looked_up[key] = prices.price(
                    region,
                    spec["service_code"],
                    filters,
                    tier=spec["tier"],
                    item=f"{item_name} in {region}",
                    refresh=refresh,
                )
            price = looked_up[key]
            try:
                quantity = formula(QuantityInput(attributes, modules, assumptions))
            except QuantityError as exc:
                raise EstimateError(str(exc)) from exc
            items.append(
                LineItem(
                    hint=hint,
                    service=spec["service"],
                    terraform_resource=node["tf_address"],
                    billing_unit=spec["billing_unit"],
                    unit_price_usd=price.unit_price_usd,
                    quantity=quantity,
                    monthly_usd=price.unit_price_usd * quantity,
                    price_fetched_at=price.fetched_at,
                    price_stale=price.stale,
                )
            )

    if not items:
        raise EstimateError("The architecture graph has nothing to price.")
    items.sort(key=lambda i: (i.service, i.terraform_resource, i.hint))
    monthly = sum((i.monthly_usd for i in items), Decimal(0)).quantize(_CENT, ROUND_HALF_UP)
    return EstimateResult(
        region=region,
        assumptions=assumptions,
        items=items,
        monthly_total=monthly,
        annual_total=monthly * 12,
        price_snapshot_at=min(i.price_fetched_at for i in items),
    )


def budget_use(monthly_total: Decimal, ceiling_usd: Decimal) -> dict[str, Any]:
    """Share of the intake budget ceiling the monthly total uses, to one decimal place."""
    percent = (monthly_total / ceiling_usd * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return {
        "ceiling_usd": format(ceiling_usd, "f"),
        "percent_used": format(percent, "f"),
        "over_budget": monthly_total > ceiling_usd,
    }
