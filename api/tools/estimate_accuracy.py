"""Compare estimates with the consultants' manual estimates (generation-pipeline NFR 3).

    docker compose run --rm api python -m tools.estimate_accuracy [scenarios.json]

For each scenario this prices the scenario's graph with its assumptions using the live AWS Pricing
API (needs credentials allowed `pricing:GetProducts`), and compares the monthly total with the
consultant's baseline. The PRD target is within 15 percent on at least 3 of 4 scenarios.

A scenario whose `baseline_monthly_usd` is null is reported as pending, not as passing, and the
run exits with status 3 while any baseline is missing, so an empty baseline file can never look
like success. Exit status: 0 target met, 1 target missed, 3 baselines missing.

Prices come from the same estimate service and pricing map the product uses, so a wrong filter in
`pricing_map.json` shows up here as a failed or off-target scenario. Run
`python -m tools.verify_pricing_map` first.

The default scenario file holds placeholder workloads; replace them with the pilot partners'.
"""

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.estimate.assumptions import Assumptions
from app.estimate.pricing import BotoPricingClient, PriceService, PricingClient
from app.estimate.service import compute_estimate

DEFAULT_SCENARIOS = (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "pilot" / "scenarios.json"
)


class _MemoryPrices:
    """A throwaway price store: this tool never writes to the database."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], Any] = {}

    def get(self, region: str, service_code: str, filter_hash: str) -> Any:
        return self.rows.get((region, service_code, filter_hash))

    def put(self, region: str, service_code: str, filter_hash: str, **values: Any) -> None:
        from types import SimpleNamespace

        self.rows[(region, service_code, filter_hash)] = SimpleNamespace(**values)


@dataclass(frozen=True)
class Outcome:
    name: str
    estimate: Decimal | None
    baseline: Decimal | None
    error: str | None = None

    @property
    def difference_percent(self) -> Decimal | None:
        if self.estimate is None or not self.baseline:
            return None
        return ((self.estimate - self.baseline) / self.baseline * 100).quantize(Decimal("0.1"))


def judge(outcomes: list[Outcome], tolerance: Decimal, required: int) -> int:
    """0 target met, 1 target missed, 3 a baseline is missing (nothing is claimed)."""
    if any(o.baseline is None for o in outcomes):
        return 3
    within = sum(
        1 for o in outcomes if (d := o.difference_percent) is not None and abs(d) <= tolerance
    )
    return 0 if within >= required else 1


def run(scenarios_path: Path, client: PricingClient | None = None) -> int:
    spec = json.loads(scenarios_path.read_text())
    tolerance = Decimal(str(spec["tolerance_percent"]))
    prices = PriceService(
        _MemoryPrices(), client or BotoPricingClient(), now=lambda: datetime.now(UTC)
    )
    outcomes: list[Outcome] = []
    for scenario in spec["scenarios"]:
        graph = json.loads((scenarios_path.parent / scenario["graph"]).read_text())
        baseline = scenario["baseline_monthly_usd"]
        baseline_d = None if baseline is None else Decimal(str(baseline))
        try:
            result = compute_estimate(graph, Assumptions(**scenario["assumptions"]), prices)
            outcomes.append(Outcome(scenario["name"], result.monthly_total, baseline_d))
        except Exception as exc:  # noqa: BLE001 - report every scenario
            outcomes.append(Outcome(scenario["name"], None, baseline_d, type(exc).__name__))

    for o in outcomes:
        diff = o.difference_percent
        if o.error:
            status = f"ERROR {o.error}"
        elif o.baseline is None:
            status = "pending (no baseline yet)"
        else:
            status = "ok" if diff is not None and abs(diff) <= tolerance else "off target"
        estimate = "-" if o.estimate is None else f"${o.estimate}"
        baseline = "-" if o.baseline is None else f"${o.baseline}"
        shown = "" if diff is None else f"  {diff:+}%"
        print(f"{o.name:28} estimate {estimate:>12}  baseline {baseline:>10}{shown}  {status}")
    code = judge(outcomes, tolerance, int(spec["required_passing"]))
    verdict = {0: "target met", 1: "target missed", 3: "baselines missing: no result"}[code]
    needed = f"within {tolerance}% on at least {spec['required_passing']} of {len(outcomes)}"
    print(f"\n{verdict} ({needed})")
    return code


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SCENARIOS))
