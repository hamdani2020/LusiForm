"""CSV export of an estimate.

Layout: header rows (version, region, price snapshot, the assumption values used), a blank row,
the column row, the line items, then the monthly and annual totals.

Spreadsheet formula injection (requirement 7.3): any cell that begins with `=`, `+`, `-`, `@`,
a tab or a carriage return is prefixed with an apostrophe, so Excel and Sheets read it as text.
That applies to every cell, not only the ones that look risky today.
"""

import csv
import io
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from app.estimate.assumptions import LABELS

COLUMNS = (
    "service",
    "terraform_resource",
    "billing_unit",
    "unit_price_usd",
    "quantity",
    "monthly_usd",
)
_DANGEROUS_START = ("=", "+", "-", "@", "\t", "\r")


def neutralize(cell: object) -> str:
    text = "" if cell is None else str(cell)
    return "'" + text if text.startswith(_DANGEROUS_START) else text


def build_csv(
    *,
    version_label: str,
    region: str,
    snapshot_at: datetime,
    assumptions: Mapping[str, Any],
    items: Iterable[Mapping[str, Any]],
    monthly_total: str,
    annual_total: str,
) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")

    def row(*cells: object) -> None:
        writer.writerow([neutralize(c) for c in cells])

    row("Version", version_label)
    row("Region", region)
    row("Price snapshot (UTC)", snapshot_at.isoformat())
    for key, label in LABELS.items():
        row(f"Assumption: {label}", assumptions.get(key, ""))
    row("Basis", "On-demand prices, USD. Excludes free tier, taxes, support plans and credits.")
    row()
    row(*COLUMNS)
    for item in items:
        row(*(item[column] for column in COLUMNS))
    row()
    row("Monthly total (USD)", "", "", "", "", monthly_total)
    row("Annual total (USD)", "", "", "", "", annual_total)
    return out.getvalue()


def estimate_csv(version_number: int, estimate: Any, assumption_set: Any) -> str:
    """The CSV of a stored estimate, as the export and the full package both need it."""
    return build_csv(
        version_label=f"v{version_number}",
        region=estimate.line_items_json["region"],
        snapshot_at=estimate.price_snapshot_at,
        assumptions=assumption_set.values_json,
        items=estimate.line_items_json["items"],
        monthly_total=format(estimate.monthly_total, "f"),
        annual_total=format(estimate.annual_total, "f"),
    )
