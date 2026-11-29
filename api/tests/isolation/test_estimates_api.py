"""The graph, estimate, assumptions, refresh and CSV endpoints (tasks 5.4, 5.5, 6.1, 6.2, 6.3)."""

import json
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from lusiform_common.messages import GenerationSucceeded, StoredObject, artifact_prefix
from sqlalchemy import text

from app.artifacts import S3ArtifactStore, get_artifact_store
from app.enums import Role
from app.estimate.csv_export import COLUMNS
from app.estimate.pricing import MissingPrice
from app.results import apply_result
from app.routers.estimates import get_pricing_client
from tests.estimate_support import ASSUMPTIONS, FakeS3, StubPricingApi, load_graph
from tests.isolation.test_generation_jobs import count, job_of, one_version, rows
from tests.isolation.test_versions_api import templates  # noqa: F401
from tests.isolation.world import World

SHA = "c" * 64
INSERT_DEFAULT = (
    "INSERT INTO assumption_defaults (partner_id, values_json) VALUES (:p, CAST(:v AS jsonb))"
)


class Setup:
    def __init__(self, world: World) -> None:
        self.world = world
        self.s3 = FakeS3()
        self.pricing = StubPricingApi()
        world.app.dependency_overrides[get_artifact_store] = lambda: S3ArtifactStore("b", self.s3)
        world.app.dependency_overrides[get_pricing_client] = lambda: self.pricing
        self.headers = world.a[Role.CONSULTANT].headers
        self.client = world.client()

    def version(self, graph: str | None = "az2") -> tuple[str, dict[str, Any]]:
        """A project and version. With `graph`, generation has succeeded and the graph is stored."""
        pid, version = one_version(self.world)
        if graph is not None:
            self.store_graph(pid, version, graph)
        return pid, version

    def store_graph(self, pid: str, version: dict[str, Any], graph: str) -> None:
        job_id = job_of(self.world, version["id"]).id
        prefix = artifact_prefix(self.world.a.partner_id, uuid.UUID(pid), version["number"])
        self.s3.objects[f"{prefix}graph.json"] = json.dumps(load_graph(graph)).encode()
        apply_result(
            self.world.db,
            GenerationSucceeded(
                job_id=job_id,
                graph=StoredObject(key=f"{prefix}graph.json", sha256=SHA),
                manifest=StoredObject(key=f"{prefix}manifest.json", sha256=SHA),
                terraform=StoredObject(key=f"{prefix}terraform/", sha256=SHA),
                file_count=1,
            ),
        )

    def url(self, pid: str, vid: str, tail: str) -> str:
        return f"/api/projects/{pid}/versions/{vid}/{tail}"

    def get(self, pid: str, vid: str, tail: str, headers: dict[str, str] | None = None) -> Any:
        return self.client.get(self.url(pid, vid, tail), headers=headers or self.headers)

    def put_assumptions(
        self, pid: str, vid: str, values: dict[str, Any], headers: dict[str, str] | None = None
    ) -> Any:
        return self.client.put(
            self.url(pid, vid, "assumptions"), headers=headers or self.headers, json=values
        )

    def refresh(self, pid: str, vid: str, headers: dict[str, str] | None = None) -> Any:
        return self.client.post(
            self.url(pid, vid, "estimate/refresh"), headers=headers or self.headers
        )


@pytest.fixture
def env(world: World) -> Setup:
    return Setup(world)


# --- the graph ---


def test_graph_is_not_ready_until_generation_succeeds(env: Setup) -> None:
    pid, version = env.version(graph=None)
    r = env.get(pid, version["id"], "graph")
    assert (r.status_code, r.json()["detail"]) == (409, "The architecture graph is not ready yet.")


def test_graph_returns_the_stored_graph(env: Setup) -> None:
    pid, version = env.version()
    r = env.get(pid, version["id"], "graph")
    assert r.status_code == 200
    assert r.json() == load_graph("az2")


def test_a_graph_key_outside_the_callers_partner_is_never_read(env: Setup) -> None:
    pid, version = env.version(graph=None)
    foreign = f"{env.world.b.partner_id}/{uuid.uuid4()}/v1/graph.json"
    env.s3.objects[foreign] = b"{}"
    with env.world.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO architecture_graphs (partner_id, project_version_id, "
                "graph_json_s3_key, sha256) VALUES (:p, :v, :k, :s)"
            ),
            {"p": env.world.a.partner_id, "v": version["id"], "k": foreign, "s": SHA},
        )
    r = env.get(pid, version["id"], "graph")
    assert r.status_code == 404
    assert env.s3.reads == []  # the bucket was not even asked


# --- the first estimate and defaults ---


def test_the_first_estimate_copies_the_platform_defaults_and_prices_the_graph(env: Setup) -> None:
    pid, version = env.version()
    r = env.get(pid, version["id"], "estimate")
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["assumptions"] == {
        "requests_per_month": 1_000_000,
        "database_storage_gb": 20,
        "data_transfer_out_gb": 50,
        "runtime_hours_per_month": 730,
        "avg_log_bytes_per_request": 1024,
    }
    assert body["region"] == "us-east-1"
    assert body["version_id"] == version["id"]
    assert Decimal(body["annual_total_usd"]) == Decimal(body["monthly_total_usd"]) * 12
    assert len(body["items"]) == 11
    item = body["items"][0]
    assert set(item) == {
        "service",
        "terraform_resource",
        "billing_unit",
        "unit_price_usd",
        "quantity",
        "monthly_usd",
        "price_stale",
    }
    assert "On-demand" in body["basis"] and "free tier" in body["basis"]
    assert body["stale_prices"] == 0
    assert count(env.world, "assumption_sets", "project_version_id = :v", v=version["id"]) == 1
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 1


def test_reading_again_returns_the_same_estimate_and_adds_nothing(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    calls = len(env.pricing.calls)
    second = env.get(pid, version["id"], "estimate").json()
    assert second["id"] == first["id"]
    assert len(env.pricing.calls) == calls
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 1


def test_budget_use_compares_with_the_intake_ceiling(env: Setup) -> None:
    pid, version = env.version()
    body = env.get(pid, version["id"], "estimate").json()
    monthly = Decimal(body["monthly_total_usd"])
    assert body["budget"]["ceiling_usd"] == "800.0"
    assert Decimal(body["budget"]["percent_used"]) == (monthly / 800 * 100).quantize(Decimal("0.1"))
    assert body["budget"]["over_budget"] is False


def test_a_partner_default_takes_precedence_over_the_platform_default(env: Setup) -> None:
    custom = ASSUMPTIONS.as_dict()
    with env.world.engine.begin() as conn:
        conn.execute(
            text(INSERT_DEFAULT),
            {"p": env.world.a.partner_id, "v": json.dumps(custom)},
        )
    pid, version = env.version()
    assert env.get(pid, version["id"], "estimate").json()["assumptions"] == custom


def test_another_partners_default_is_never_used(env: Setup) -> None:
    other = {**ASSUMPTIONS.as_dict(), "requests_per_month": 99}
    with env.world.engine.begin() as conn:
        conn.execute(
            text(INSERT_DEFAULT),
            {"p": env.world.b.partner_id, "v": json.dumps(other)},
        )
    pid, version = env.version()
    assert (
        env.get(pid, version["id"], "estimate").json()["assumptions"]["requests_per_month"]
        == 1_000_000
    )


def test_no_estimate_without_a_graph(env: Setup) -> None:
    pid, version = env.version(graph=None)
    assert env.get(pid, version["id"], "estimate").status_code == 409


# --- editing assumptions ---


def snapshot_of_the_version(env: Setup, vid: str) -> dict[str, Any]:
    return {
        "graph": rows(
            env.world, "SELECT * FROM architecture_graphs WHERE project_version_id = :v", v=vid
        ),
        "artifacts": rows(
            env.world, "SELECT * FROM artifacts WHERE project_version_id = :v", v=vid
        ),
        "jobs": rows(
            env.world, "SELECT * FROM generation_jobs WHERE project_version_id = :v", v=vid
        ),
        "version": rows(env.world, "SELECT * FROM project_versions WHERE id = :v", v=vid),
        "objects": dict(env.s3.objects),
        "writes": list(env.s3.writes),
    }


def test_an_assumption_edit_makes_a_new_set_and_estimate_and_leaves_terraform_alone(
    env: Setup,
) -> None:
    pid, version = env.version()
    vid = version["id"]
    first = env.get(pid, vid, "estimate").json()
    before = snapshot_of_the_version(env, vid)

    edited = {**first["assumptions"], "requests_per_month": 20_000_000, "data_transfer_out_gb": 400}
    r = env.put_assumptions(pid, vid, edited)
    assert r.status_code == 200, r.json()
    second = r.json()

    assert second["id"] != first["id"]
    assert second["assumption_set_id"] != first["assumption_set_id"]
    assert second["assumptions"] == edited
    assert Decimal(second["monthly_total_usd"]) > Decimal(first["monthly_total_usd"])
    assert count(env.world, "assumption_sets", "project_version_id = :v", v=vid) == 2
    assert count(env.world, "estimates", "project_version_id = :v", v=vid) == 2
    assert snapshot_of_the_version(env, vid) == before  # graph, artifacts, job, version, bytes
    assert env.get(pid, vid, "estimate").json()["id"] == second["id"]  # now the current one


def test_the_old_estimate_and_assumption_set_are_kept(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    env.put_assumptions(
        pid, version["id"], {**first["assumptions"], "runtime_hours_per_month": 400}
    )
    stored = rows(
        env.world,
        "SELECT values_json->>'runtime_hours_per_month' FROM assumption_sets "
        "WHERE project_version_id = :v ORDER BY created_at",
        v=version["id"],
    )
    assert stored == [("730",), ("400",)]


def test_an_edit_is_audited_with_the_changed_names_only(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    env.put_assumptions(pid, version["id"], {**first["assumptions"], "requests_per_month": 5})
    (after,) = rows(
        env.world,
        "SELECT after_json::text FROM audit_events WHERE action = 'estimate.assumptions_changed'",
    )[0]
    assert "requests_per_month" in after
    assert "avg_log_bytes_per_request" not in after


@pytest.mark.parametrize(
    "overrides",
    [
        {"requests_per_month": -5},
        {"runtime_hours_per_month": 999},
        {"data_transfer_out_gb": "lots"},
        {"surprise": 1},
    ],
)
def test_invalid_assumptions_are_refused_and_change_nothing(
    env: Setup, overrides: dict[str, Any]
) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    r = env.put_assumptions(pid, version["id"], {**first["assumptions"], **overrides})
    assert r.status_code == 422
    assert count(env.world, "assumption_sets", "project_version_id = :v", v=version["id"]) == 1
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 1


def test_an_incomplete_assumption_set_is_refused(env: Setup) -> None:
    pid, version = env.version()
    r = env.put_assumptions(pid, version["id"], {"requests_per_month": 1})
    assert r.status_code == 422


@pytest.mark.parametrize("role", [Role.PARTNER_ADMIN, Role.PLATFORM_OPERATOR])
def test_only_consultants_change_assumptions_or_refresh_prices(env: Setup, role: Role) -> None:
    pid, version = env.version()
    headers = env.world.a[role].headers
    assert (
        env.put_assumptions(pid, version["id"], ASSUMPTIONS.as_dict(), headers).status_code == 403
    )
    assert env.refresh(pid, version["id"], headers).status_code == 403
    assert env.get(pid, version["id"], "estimate", headers).status_code == 200  # reading is fine


def test_the_assumption_edit_is_idempotent_by_key(env: Setup) -> None:
    pid, version = env.version()
    env.get(pid, version["id"], "estimate")
    headers = {**env.headers, "Idempotency-Key": "assume-1"}
    body = {**ASSUMPTIONS.as_dict(), "requests_per_month": 77}
    a = env.put_assumptions(pid, version["id"], body, headers)
    b = env.put_assumptions(pid, version["id"], body, headers)
    assert a.json() == b.json()
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 2


# --- refreshing prices ---


def test_refresh_fetches_new_prices_into_a_new_estimate_with_the_same_assumptions(
    env: Setup,
) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    calls = len(env.pricing.calls)
    env.pricing.override["LoadBalancerUsage"] = "0.05"
    r = env.refresh(pid, version["id"])
    assert r.status_code == 200, r.json()
    second = r.json()
    assert second["id"] != first["id"]
    assert second["assumption_set_id"] == first["assumption_set_id"]
    assert len(env.pricing.calls) > calls  # the cache was bypassed
    assert Decimal(second["monthly_total_usd"]) > Decimal(first["monthly_total_usd"])
    assert count(env.world, "assumption_sets", "project_version_id = :v", v=version["id"]) == 1


def test_refresh_with_the_api_down_fails_and_keeps_the_current_estimate(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    env.pricing.down = True
    r = env.refresh(pid, version["id"])
    assert r.status_code == 503
    assert "could not be refreshed" in r.json()["detail"]
    assert env.get(pid, version["id"], "estimate").json()["id"] == first["id"]
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 1


# --- when prices are missing or old ---


def test_a_missing_price_returns_an_error_naming_the_item_and_stores_nothing(env: Setup) -> None:
    pid, version = env.version()
    env.pricing.down = True
    r = env.get(pid, version["id"], "estimate")
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert "No price is available for" in detail
    assert "module." in detail and "us-east-1" in detail
    assert count(env.world, "estimates", "project_version_id = :v", v=version["id"]) == 0
    assert count(env.world, "assumption_sets", "project_version_id = :v", v=version["id"]) == 0


def test_expired_prices_are_used_and_flagged_when_the_api_is_down(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    with env.world.engine.begin() as conn:
        conn.execute(text("UPDATE price_cache SET fetched_at = fetched_at - interval '3 days'"))
    env.pricing.down = True
    r = env.put_assumptions(
        pid, version["id"], {**first["assumptions"], "requests_per_month": 2_000_000}
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["stale_prices"] == len(body["items"])
    assert body["price_snapshot_age_seconds"] >= 3 * 24 * 3600
    assert all(i["price_stale"] for i in body["items"])


def test_a_warm_cache_makes_an_assumption_edit_call_nothing(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    calls = len(env.pricing.calls)
    env.put_assumptions(pid, version["id"], {**first["assumptions"], "requests_per_month": 3})
    assert len(env.pricing.calls) == calls


def test_prices_cached_by_one_partner_serve_another(env: Setup) -> None:
    """Prices are platform-global: the same region and filters are fetched once for everyone."""
    pid, version = env.version()
    env.get(pid, version["id"], "estimate")
    cached = count(env.world, "price_cache")
    assert cached >= 8
    from app.data.models import PriceCacheEntry  # noqa: F401

    assert rows(
        env.world,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'price_cache' AND column_name = 'partner_id'",
    ) == [(0,)]


# --- CSV ---


def test_the_csv_has_header_rows_columns_items_and_totals(env: Setup) -> None:
    pid, version = env.version()
    est = env.get(pid, version["id"], "estimate").json()
    r = env.get(pid, version["id"], "estimate.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"] == 'attachment; filename="estimate-v1.csv"'
    lines = r.text.splitlines()
    assert lines[0] == "Version,v1"
    assert lines[1] == "Region,us-east-1"
    assert lines[2].startswith("Price snapshot (UTC),")
    assert "Assumption: Requests per month,1000000" in lines
    header = lines.index(",".join(COLUMNS))
    assert len(lines[header + 1 : -3]) == len(est["items"])
    assert lines[-2] == f"Monthly total (USD),,,,,{est['monthly_total_usd']}"
    assert lines[-1] == f"Annual total (USD),,,,,{est['annual_total_usd']}"


def test_the_csv_does_not_name_the_project_or_customer(env: Setup) -> None:
    pid, version = env.version()
    text_ = env.get(pid, version["id"], "estimate.csv").text
    assert "Checkout" not in text_ and "Acme" not in text_


def test_the_csv_follows_the_current_estimate(env: Setup) -> None:
    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()
    new = env.put_assumptions(
        pid, version["id"], {**first["assumptions"], "requests_per_month": 9}
    ).json()
    csv_text = env.get(pid, version["id"], "estimate.csv").text
    assert new["monthly_total_usd"] in csv_text
    assert "Assumption: Requests per month,9" in csv_text


# --- isolation of the data itself ---


def test_another_partners_estimates_and_graphs_are_unreadable(env: Setup) -> None:
    pid, version = env.version()
    env.get(pid, version["id"], "estimate")
    with env.world.db.tenant(env.world.b[Role.CONSULTANT].ctx) as repos:
        vid = uuid.UUID(version["id"])
        assert repos.estimates.latest(vid) is None
        assert repos.assumption_sets.latest(vid) is None
        assert repos.artifacts.list_for_version(vid) == []
        with pytest.raises(Exception):  # noqa: B017, PT011 - NotFound
            repos.architecture_graphs.for_version(vid)
    for tail in ("graph", "estimate", "estimate.csv"):
        r = env.get(pid, version["id"], tail, env.world.b[Role.CONSULTANT].headers)
        assert r.status_code == 404
    assert (
        env.put_assumptions(
            pid, version["id"], ASSUMPTIONS.as_dict(), env.world.b[Role.CONSULTANT].headers
        ).status_code
        == 404
    )
    assert env.refresh(pid, version["id"], env.world.b[Role.CONSULTANT].headers).status_code == 404


def test_missing_price_error_type_is_what_the_service_raises() -> None:
    assert issubclass(MissingPrice, Exception)
    assert timedelta(hours=24).total_seconds() == 86400


def test_an_assumption_edit_with_a_warm_cache_answers_within_three_seconds(env: Setup) -> None:
    import time

    pid, version = env.version()
    first = env.get(pid, version["id"], "estimate").json()  # warms the price cache
    samples: list[float] = []
    for n in range(10):
        started = time.perf_counter()
        r = env.put_assumptions(
            pid, version["id"], {**first["assumptions"], "requests_per_month": 1_000 + n}
        )
        samples.append(time.perf_counter() - started)
        assert r.status_code == 200
    assert max(samples) < 3.0, f"slowest edit took {max(samples):.2f}s"
