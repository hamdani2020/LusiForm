"""Shared fakes and fixtures for estimate tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.estimate.assumptions import Assumptions
from app.estimate.pricing import (
    FetchedPrice,
    Filter,
    PriceService,
    PricingUnavailable,
)

GOLDEN = Path(__file__).resolve().parents[2] / "worker" / "tests" / "golden"

ASSUMPTIONS = Assumptions(
    requests_per_month=3_000_000,
    database_storage_gb=20,
    data_transfer_out_gb=100,
    runtime_hours_per_month=730,
    avg_log_bytes_per_request=1024,
)


def load_graph(name: str) -> dict[str, Any]:
    path = GOLDEN / f"{name}.graph.json"
    if not path.exists():
        pytest.skip("the worker's golden graphs are not mounted in this container")
    loaded: dict[str, Any] = json.loads(path.read_text())
    return loaded


# Unit prices by a fragment of the Pricing API filters. Easy numbers, so totals can be checked
# by hand. A real price is never used in a test.
PRICES: dict[str, str] = {
    "Fargate-vCPU-Hours": "0.04",
    "Fargate-GB-Hours": "0.005",
    "PublicIPv4": "0.01",
    "LoadBalancerUsage": "0.02",
    "LCUUsage": "0.008",
    "Database Instance": "0.10",
    "Database Storage": "0.12",
    "DataProcessing-Bytes": "0.50",
    "KMS-Keys": "1.00",
    "AWS Outbound": "0.09",
}


def price_for(filters: Sequence[Filter]) -> Decimal:
    flat = " ".join(value for _, value in filters)
    for fragment, price in PRICES.items():
        if fragment in flat:
            return Decimal(price)
    raise AssertionError(f"no test price for {flat}")


class StubPricingApi:
    """A Pricing API stand-in: serves `PRICES`, records calls, and can be switched off."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Filter, ...]]] = []
        self.down = False
        self.override: dict[str, str] = {}

    def fetch(self, service_code: str, filters: Sequence[Filter], tier: str) -> FetchedPrice:
        self.calls.append((service_code, tuple(filters)))
        if self.down:
            raise PricingUnavailable("ConnectTimeoutError")
        flat = " ".join(v for _, v in filters)
        for fragment, price in self.override.items():
            if fragment in flat:
                return FetchedPrice(Decimal(price), "unit", "SKU-1")
        return FetchedPrice(price_for(filters), "unit", "SKU-1")


class MemoryStore:
    """An in-memory `PriceStore` with the repository's `get`/`put` shape."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], SimpleNamespace] = {}

    def get(self, region: str, service_code: str, filter_hash: str) -> Any:
        return self.rows.get((region, service_code, filter_hash))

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
    ) -> None:
        self.rows[(region, service_code, filter_hash)] = SimpleNamespace(
            unit_price_usd=unit_price_usd, unit=unit, raw_sku=raw_sku, fetched_at=fetched_at
        )

    def age_all(self, by: timedelta) -> None:
        for row in self.rows.values():
            row.fetched_at -= by


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by


def make_prices() -> tuple[PriceService, StubPricingApi, MemoryStore, Clock]:
    api, store, clock = StubPricingApi(), MemoryStore(), Clock()
    return PriceService(store, api, now=clock), api, store, clock


class FakeS3:
    """A boto3-shaped S3 client holding objects in memory. Counts reads and writes."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.reads: list[str] = []
        self.writes: list[str] = []
        self.presigned: list[dict[str, Any]] = []

    def generate_presigned_url(
        self,
        operation: str,
        *,
        Params: dict[str, Any],
        ExpiresIn: int,  # noqa: N803
    ) -> str:
        self.presigned.append({"operation": operation, "expires": ExpiresIn, **Params})
        return f"https://s3.test/{Params['Bucket']}/{Params['Key']}?X-Amz-Expires={ExpiresIn}"

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        if Key not in self.objects:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **_: Any) -> None:  # noqa: N803
        self.writes.append(Key)
        self.objects[Key] = Body

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        self.reads.append(Key)
        if Key not in self.objects:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[Key]
        return {"Body": SimpleNamespace(read=lambda: body)}
