"""The endpoint table for the tenant isolation suite.

EVERY route the app registers must appear here with a classification. The coverage
test fails when a route is missing, so a new endpoint cannot ship without deciding
how isolation is proven for it:

- PUBLIC: no auth, no tenant data (health).
- SELF: returns only the caller's own identity; no id taken from the client.
- OPERATOR: cross-partner by design; platform_operator only, audited.
- COLLECTION: list or create within the caller's own partner; no id from the client.
  The suite checks reads return only the caller's rows and writes land in the
  caller's partner whatever hints the client sends.
- TENANT: acts on a tenant-owned resource named by id in the path. The suite sends
  partner B's token with partner A's resource id and requires 404 identical to a
  missing id, and requires A's rows to be unchanged afterwards.

For TENANT entries, `ids` maps each path parameter to a key of partner A's seeded
ids (see `Party.ids` in conftest.py).
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute


class Kind(StrEnum):
    PUBLIC = "public"
    SELF = "self"
    OPERATOR = "operator"
    TENANT = "tenant"
    COLLECTION = "collection"  # caller's own partner collection; no id taken from the client


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str  # route template, exactly as registered, e.g. /api/projects/{project_id}
    kind: Kind
    ids: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    query: dict[str, str] = field(default_factory=dict)  # query param -> key of A's seeded ids

    @property
    def key(self) -> tuple[str, str]:
        return (self.method, self.path)

    def __repr__(self) -> str:
        return f"{self.method} {self.path} [{self.kind.value}]"


# Add every new route here. Tenant-resource routes are added by the specs that create them.
ENDPOINTS: list[Endpoint] = [
    Endpoint("GET", "/api/health", Kind.PUBLIC),
    Endpoint("GET", "/api/me", Kind.SELF),
    Endpoint("GET", "/api/admin/partners", Kind.OPERATOR),
    Endpoint("GET", "/api/projects", Kind.COLLECTION),
    Endpoint("POST", "/api/projects", Kind.COLLECTION),
    Endpoint("GET", "/api/projects/{project_id}", Kind.TENANT, {"project_id": "project_id"}),
    Endpoint("GET", "/api/projects/{project_id}/intake", Kind.TENANT, {"project_id": "project_id"}),
    Endpoint(
        "PUT",
        "/api/projects/{project_id}/intake",
        Kind.TENANT,
        {"project_id": "project_id"},
        body={"intake": {"expected_users": 10}},
    ),
    Endpoint(
        "POST", "/api/projects/{project_id}/versions", Kind.TENANT, {"project_id": "project_id"}
    ),
    Endpoint(
        "GET", "/api/projects/{project_id}/versions", Kind.TENANT, {"project_id": "project_id"}
    ),
    Endpoint(
        "GET",
        "/api/projects/{project_id}/versions/compare",
        Kind.TENANT,
        {"project_id": "seed_project_id"},
        query={"a": "version_id", "b": "version_id"},
    ),
    Endpoint(
        "GET",
        "/api/projects/{project_id}/versions/{version_id}",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    Endpoint(
        "PUT",
        "/api/projects/{project_id}/versions/{version_id}/parameters",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
        body={"parameters": {"network": {"az_count": 2}}},
    ),
    Endpoint(
        "POST",
        "/api/projects/{project_id}/versions/{version_id}/generate",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    Endpoint(
        "GET",
        "/api/projects/{project_id}/versions/{version_id}/generation",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    Endpoint("GET", "/api/jobs/{job_id}", Kind.TENANT, {"job_id": "job_id"}),
    *[
        Endpoint(
            method,
            f"/api/projects/{{project_id}}/versions/{{version_id}}/{tail}",
            Kind.TENANT,
            {"project_id": "seed_project_id", "version_id": "version_id"},
            body=body,
        )
        for method, tail, body in (
            ("GET", "graph", None),
            ("GET", "estimate", None),
            (
                "PUT",
                "assumptions",
                {
                    "requests_per_month": 1,
                    "database_storage_gb": 1,
                    "data_transfer_out_gb": 1,
                    "runtime_hours_per_month": 1,
                    "avg_log_bytes_per_request": 1,
                },
            ),
            ("POST", "estimate/refresh", None),
            ("GET", "estimate.csv", None),
        )
    ],
    # The Terraform stage (validation-and-packaging): files, validation results, report.
    *[
        Endpoint(
            "GET",
            f"/api/projects/{{project_id}}/versions/{{version_id}}/{tail}",
            Kind.TENANT,
            {"project_id": "seed_project_id", "version_id": "version_id"},
            query=query,
        )
        for tail, query in (
            ("files", {}),
            ("files/content", {"path": "version_id"}),
            ("validation", {}),
            ("validation/findings", {}),
            ("validation/report", {}),
        )
    ],
    Endpoint(
        "GET",
        "/api/projects/{project_id}/versions/{version_id}/handoff",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    Endpoint(
        "POST",
        "/api/projects/{project_id}/versions/{version_id}/downloads",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
        body={"kind": "base"},
    ),
    # The Diagram stage (diagram spec): status, preview, downloads, and the diagram request.
    *[
        Endpoint(
            method,
            f"/api/projects/{{project_id}}/versions/{{version_id}}/{tail}",
            Kind.TENANT,
            {"project_id": "seed_project_id", "version_id": "version_id"},
        )
        for method, tail in (
            ("POST", "diagram"),
            ("GET", "diagram"),
            ("GET", "diagram/preview.svg"),
            ("GET", "diagram.drawio"),
            ("GET", "diagram.svg"),
        )
    ],
    # Sandbox deployment (sandbox-deployment spec). The partner admin routes act on the caller's
    # own partner only; the version and plan routes name a resource by id.
    Endpoint("POST", "/api/admin/sandbox-accounts", Kind.COLLECTION),
    Endpoint("GET", "/api/admin/sandbox-accounts", Kind.COLLECTION),
    Endpoint("POST", "/api/admin/sandbox-accounts/verify", Kind.COLLECTION),
    Endpoint("GET", "/api/admin/sandbox-accounts/setup", Kind.COLLECTION),
    Endpoint("PUT", "/api/admin/approval-policy", Kind.COLLECTION),
    Endpoint("GET", "/api/admin/live-resources", Kind.COLLECTION),
    Endpoint(
        "GET",
        "/api/projects/{project_id}/versions/{version_id}/sandbox",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    Endpoint(
        "POST",
        "/api/projects/{project_id}/versions/{version_id}/sandbox/plans",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
        body={"container_image": "registry.example.com/app:1"},
    ),
    Endpoint(
        "POST",
        "/api/projects/{project_id}/versions/{version_id}/sandbox/teardown-plans",
        Kind.TENANT,
        {"project_id": "seed_project_id", "version_id": "version_id"},
    ),
    *[
        Endpoint(
            method,
            f"/api/sandbox/plans/{{plan_id}}{tail}",
            Kind.TENANT,
            {"plan_id": "plan_id"},
            body=body,
        )
        for method, tail, body in (
            ("GET", "", None),
            ("GET", "/text", None),
            ("GET", "/changes", None),
            ("GET", "/drift", None),
            ("GET", "/log", None),
            ("POST", "/approvals", {"plan_hash": "a" * 64}),
            ("POST", "/apply", None),
            ("POST", "/destroy", None),
        )
    ],
    # Platform-global, read-only template catalog: same for every partner, no tenant rows.
    Endpoint("GET", "/api/templates/startup/current/schema", Kind.COLLECTION),
]


def registered_routes(app: FastAPI) -> set[tuple[str, str]]:
    """(method, path template) for every API route on the app."""
    out: set[tuple[str, str]] = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                out.add((method, route.path))
    return out
