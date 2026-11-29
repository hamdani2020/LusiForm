"""CSV layout and spreadsheet formula-injection neutralization (task 6.2)."""

import csv
import io
from datetime import UTC, datetime

import pytest

from app.estimate.csv_export import COLUMNS, build_csv, neutralize


@pytest.mark.parametrize(
    "danger", ["=1+1", "+1", "-1", "@SUM(A1)", "\tcmd", "\rcmd", '=HYPERLINK("x")']
)
def test_cells_that_start_like_formulas_get_an_apostrophe(danger: str) -> None:
    assert neutralize(danger) == "'" + danger


@pytest.mark.parametrize("safe", ["", "plain", "a=b", "1.50", "x+y", " =spaced", "Multi-AZ"])
def test_other_cells_are_untouched(safe: str) -> None:
    assert neutralize(safe) == safe


def test_non_strings_are_written_as_text() -> None:
    assert neutralize(None) == ""
    assert neutralize(12) == "12"


def make(items: list[dict[str, str]]) -> str:
    return build_csv(
        version_label="v2",
        region="us-east-1",
        snapshot_at=datetime(2026, 11, 1, tzinfo=UTC),
        assumptions={"requests_per_month": 5},
        items=items,
        monthly_total="10.00",
        annual_total="120.00",
    )


def item(**overrides: str) -> dict[str, str]:
    base = {c: "x" for c in COLUMNS}
    base.update(overrides)
    return base


def test_hostile_text_in_any_cell_is_neutralized_after_parsing() -> None:
    out = make(
        [
            item(
                service="=cmd|' /C calc'!A0",
                terraform_resource="@evil",
                billing_unit="-2+3",
                unit_price_usd="+1",
            )
        ]
    )
    for row in csv.reader(io.StringIO(out)):
        for cell in row:
            assert not cell.startswith(("=", "+", "-", "@", "\t", "\r")), cell
    assert "'=cmd" in out


def test_layout_is_headers_blank_columns_items_totals() -> None:
    rows = list(csv.reader(io.StringIO(make([item(service="AWS Fargate")]))))
    assert rows[0] == ["Version", "v2"]
    assert rows[1] == ["Region", "us-east-1"]
    assert rows[2][0] == "Price snapshot (UTC)"
    assert any(r[0] == "Assumption: Requests per month" and r[1] == "5" for r in rows)
    blank = rows.index([])
    assert rows[blank + 1] == list(COLUMNS)
    assert rows[blank + 2][0] == "AWS Fargate"
    assert rows[-2] == ["Monthly total (USD)", "", "", "", "", "10.00"]
    assert rows[-1] == ["Annual total (USD)", "", "", "", "", "120.00"]


def test_commas_and_quotes_survive_a_round_trip() -> None:
    rows = list(csv.reader(io.StringIO(make([item(service='A, "B"')]))))
    assert [r[0] for r in rows if r and r[0].startswith("A,")] == ['A, "B"']
