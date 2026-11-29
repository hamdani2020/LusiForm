"""Check `pricing_map.json` against the live AWS Pricing API. Run by hand, with credentials.

    docker compose run --rm api python -m tools.verify_pricing_map [region ...]

For every pricing hint and region this builds the same filters the estimate service builds and
asks the Pricing API for one price. It prints one line per query: the price found, or what went
wrong (not found, more than one price, API error). Exit status is 1 if any query failed.

The filters in the map are not verified against the real API (they could not be checked offline),
so run this before relying on estimates, and fix any entry that does not return exactly one price.
The map is data only: a fix is an edit to `app/estimate/pricing_map.json`.

It needs AWS credentials allowed `pricing:GetProducts`; it reads nothing else and writes nothing.
It sends only product filters, never any project data.
"""

import sys

from app.estimate.pricing import BotoPricingClient, PricingError
from app.estimate.service import load_pricing_map

# Placeholder values for the filters that depend on the graph, covering the template's range.
VARIANTS = (
    {"instance_class": "db.t3.small", "deployment_option": "Single-AZ"},
    {"instance_class": "db.t3.small", "deployment_option": "Multi-AZ"},
)


def main(regions: list[str]) -> int:
    mapping = load_pricing_map()
    client = BotoPricingClient()
    failures = 0
    for region in regions or sorted(mapping["regions"]):
        info = mapping["regions"][region]
        for hint, spec in sorted(mapping["hints"].items()):
            needs_graph = any(
                "{instance_class}" in v or "{deployment_option}" in v for _, v in spec["filters"]
            )
            for extra in VARIANTS if needs_graph else ({},):
                fill = {"location": info["location"], "prefix": info["usage_prefix"], **extra}
                filters = [(f, v.format_map(fill)) for f, v in spec["filters"]]
                label = f"{region:10} {hint:28} {' '.join(extra.values())}".rstrip()
                try:
                    price = client.fetch(spec["service_code"], filters, spec["tier"])
                    print(f"ok    {label}  {price.unit_price_usd} per {price.unit}")
                except PricingError as exc:
                    failures += 1
                    print(f"FAIL  {label}  {type(exc).__name__}: {exc}")
    print(f"\n{failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
