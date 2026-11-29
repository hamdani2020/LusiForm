"""The Terraform stage's read endpoints: files, validation results, report (tasks 5.1 to 5.3)."""

import hashlib
import json
import uuid
from typing import Any

import pytest
from lusiform_common.messages import GenerationSucceeded, StoredObject, artifact_prefix
from lusiform_common.validation import TOOLS, Finding

from app.artifacts import S3ArtifactStore, get_artifact_store
from app.enums import Role
from app.results import apply_result
from tests.estimate_support import FakeS3
from tests.isolation.test_generation_jobs import SHA, job_of, one_version, rows
from tests.isolation.test_validation_pipeline import (
    pass_parity,
    passing,
    report_for,
    result,
    validate_job,
)
from tests.isolation.world import World

MAIN_TF = (
    'terraform {\n  required_version = ">= 1.10.0"\n  required_providers {\n    aws = {\n'
    '      source  = "hashicorp/aws"\n      version = "~> 5.47"\n    }\n  }\n}\n'
)
NETWORK_TF = 'resource "aws_vpc" "this" {\n  cidr_block = "10.0.0.0/16"\n}\n'


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class Stage:
    def __init__(self, world: World) -> None:
        self.world = world
        self.s3 = FakeS3()
        world.app.dependency_overrides[get_artifact_store] = lambda: S3ArtifactStore(
            "b", self.s3, self.s3
        )
        self.headers = world.a[Role.CONSULTANT].headers
        self.client = world.client()
        self.pid, self.version = one_version(world)
        self.prefix = artifact_prefix(
            world.a.partner_id, uuid.UUID(self.pid), self.version["number"]
        )
        self.files = {
            "main.tf": MAIN_TF.encode(),
            "modules/network/main.tf": NETWORK_TF.encode(),
        }

    def generate(self) -> None:
        for path, content in self.files.items():
            self.s3.objects[f"{self.prefix}terraform/{path}"] = content
        manifest = json.dumps(
            {
                "schema": "lusiform.manifest/1",
                "template": "startup",
                "template_version": "1.0.0",
                "files": {p: sha(c) for p, c in sorted(self.files.items())},
            },
            sort_keys=True,
        ).encode()
        self.s3.objects[f"{self.prefix}manifest.json"] = manifest
        self.manifest_sha = sha(manifest)
        apply_result(
            self.world.db,
            GenerationSucceeded(
                job_id=job_of(self.world, self.version["id"]).id,
                graph=StoredObject(key=f"{self.prefix}graph.json", sha256=SHA),
                manifest=StoredObject(key=f"{self.prefix}manifest.json", sha256=self.manifest_sha),
                terraform=StoredObject(key=f"{self.prefix}terraform/", sha256=SHA),
                file_count=len(self.files),
            ),
        )

    def url(self, tail: str) -> str:
        return f"/api/projects/{self.pid}/versions/{self.version['id']}/{tail}"

    def get(self, tail: str, **params: Any) -> Any:
        return self.client.get(self.url(tail), headers=self.headers, params=params)

    def validate(
        self,
        results: list[Any] | None = None,
        findings: list[Finding] | None = None,
        parity: bool = True,
    ) -> Any:
        job_id = validate_job(self.world, self.version["id"])
        finished, store = report_for(
            self.version,
            job_id,
            self.world,
            results or passing(),
            findings,
            manifest=self.manifest_sha,
        )
        self.s3.objects.update(store.objects)
        if parity:
            pass_parity(self.world, self.version["id"])
        apply_result(self.world.db, finished, store=S3ArtifactStore("b", self.s3, self.s3))
        return finished


@pytest.fixture
def stage(world: World) -> Stage:
    return Stage(world)


# --- 5.1 files -------------------------------------------------------------------------------


def test_files_are_not_available_before_generation(stage: Stage) -> None:
    assert stage.get("files").status_code == 404
    assert stage.get("files/content", path="main.tf").status_code == 404


def test_the_tree_is_the_manifest_with_template_and_provider_facts(stage: Stage) -> None:
    stage.generate()
    got = stage.get("files")
    assert got.status_code == 200
    body = got.json()
    assert [f["path"] for f in body["files"]] == ["main.tf", "modules/network/main.tf"]
    assert body["files"][0]["sha256"] == sha(MAIN_TF.encode())
    assert (body["template"], body["template_version"]) == ("startup", "1.0.0")
    assert body["manifest_sha256"] == stage.manifest_sha
    assert body["terraform_constraint"] == ">= 1.10.0"
    assert body["aws_provider_constraint"] == "~> 5.47"


def test_content_has_the_text_and_a_line_count(stage: Stage) -> None:
    stage.generate()
    got = stage.get("files/content", path="modules/network/main.tf").json()
    assert got["content"] == NETWORK_TF
    assert got["line_count"] == 3
    assert got["sha256"] == sha(NETWORK_TF.encode())


@pytest.mark.parametrize(
    "path",
    [
        "../manifest.json",
        "../../graph.json",
        "modules/../main.tf",
        "modules/network/../../main.tf",
        "./main.tf",
        "/main.tf",
        "/etc/passwd",
        "main.tf/",
        "MAIN.TF",
        "terraform/main.tf",
        "manifest.json",
        "graph.json",
        "main.tf\x00.png",
        "..%2fmanifest.json",
        "%2e%2e/manifest.json",
        "modules",
        "modules/",
        "validation/x/validation-report.json",
        " main.tf",
        "main.tf ",
    ],
)
def test_any_path_outside_the_manifest_is_a_404_and_nothing_else_is_read(
    stage: Stage, path: str
) -> None:
    stage.generate()
    stage.s3.reads.clear()
    assert stage.get("files/content", path=path).status_code == 404
    assert stage.s3.reads == [f"{stage.prefix}manifest.json"]  # only the manifest, never the path


def test_a_stored_file_that_differs_from_the_manifest_is_refused(stage: Stage) -> None:
    stage.generate()
    stage.s3.objects[f"{stage.prefix}terraform/main.tf"] = b"# edited behind our back\n"
    assert stage.get("files/content", path="main.tf").status_code == 409


def test_a_manifest_that_differs_from_its_recorded_hash_is_refused(stage: Stage) -> None:
    stage.generate()
    stage.s3.objects[f"{stage.prefix}manifest.json"] += b" "
    assert stage.get("files").status_code == 409


@pytest.mark.parametrize("method", ["PUT", "POST", "PATCH", "DELETE"])
@pytest.mark.parametrize("tail", ["files", "files/content", "validation", "validation/report"])
def test_there_is_no_way_to_write_a_file_or_a_result(stage: Stage, method: str, tail: str) -> None:
    stage.generate()
    r = stage.client.request(method, stage.url(tail), headers=stage.headers, json={"content": "x"})
    assert r.status_code == 405


def test_every_role_of_the_partner_can_read_the_files(stage: Stage) -> None:
    stage.generate()
    for role in Role:
        got = stage.client.get(stage.url("files"), headers=stage.world.a[role].headers)
        assert got.status_code == 200, role


# --- 5.2 validation --------------------------------------------------------------------------


def test_validation_reads_queued_until_a_result_arrives(stage: Stage) -> None:
    stage.generate()
    body = stage.get("validation").json()
    assert body["state"] == "queued" and body["tools"] == []
    assert body["gate"]["passed"] is False and body["export_allowed"] is False
    assert body["report_available"] is False
    assert stage.get("validation/findings").json() == {"total": 0, "items": []}
    assert stage.get("validation/report").status_code == 404


def test_results_match_the_stored_runs(stage: Stage) -> None:
    stage.generate()
    results = [
        result("terraform_fmt"),
        result("terraform_validate"),
        result("tflint"),
        result("checkov", low=2),
    ]
    findings = [
        Finding(
            tool="checkov",
            rule_id="CKV_AWS_158",
            severity="LOW",
            message="logs",
            file="main.tf",
            line=4,
        ),
        Finding(tool="checkov", rule_id="CKV_AWS_338", severity="LOW", message="retention"),
    ]
    stage.validate(results, findings)
    body = stage.get("validation").json()

    assert body["state"] == "finished"
    assert [t["tool"] for t in body["tools"]] == list(TOOLS)
    stored = {
        r.tool: r
        for r in rows(
            stage.world,
            "SELECT tool, tool_version, exit_code, status, severity_counts_json "
            "FROM validation_runs WHERE validation_job_id = :j",
            j=body["job_id"],
        )
    }
    assert set(stored) == set(TOOLS)
    for tool in body["tools"]:
        row = stored[tool["tool"]]
        assert (tool["status"], tool["tool_version"], tool["exit_code"]) == (
            row.status,
            row.tool_version,
            row.exit_code,
        )
        assert tool["severity_counts"] == {
            k: row.severity_counts_json.get(k, 0) for k in ("HIGH", "MEDIUM", "LOW")
        }
    assert body["totals"] == {"HIGH": 0, "MEDIUM": 0, "LOW": 2}
    assert body["gate"] == {"passed": True, "reasons": []}
    assert body["parity_passed"] is True and body["export_allowed"] is True
    assert body["report_available"] is True


def test_a_blocking_result_reports_why(stage: Stage) -> None:
    stage.generate()
    results = [result("checkov", "failed", high=2) if r.tool == "checkov" else r for r in passing()]
    stage.validate(results, parity=False)
    body = stage.get("validation").json()
    assert body["gate"]["passed"] is False
    assert any("checkov" in reason for reason in body["gate"]["reasons"])
    assert body["export_allowed"] is False
    assert body["totals"]["HIGH"] == 2


def test_findings_filter_by_severity_and_tool_and_page(stage: Stage) -> None:
    stage.generate()
    findings = [
        Finding(
            tool="checkov",
            rule_id=f"CKV_{i}",
            severity="HIGH" if i == 0 else "LOW",
            message=f"m{i}",
            file="main.tf",
            line=i + 1,
        )
        for i in range(5)
    ] + [Finding(tool="tflint", rule_id="aws_x", severity="MEDIUM", message="w")]
    results = [
        result("checkov", "failed", high=1, low=4) if r.tool == "checkov" else r for r in passing()
    ]
    stage.validate(results, findings)

    everything = stage.get("validation/findings").json()
    assert everything["total"] == 6
    assert everything["items"][0]["severity"] == "HIGH"  # most severe first
    assert [f["severity"] for f in everything["items"]] == [
        "HIGH",
        "MEDIUM",
        "LOW",
        "LOW",
        "LOW",
        "LOW",
    ]
    assert stage.get("validation/findings", severity="HIGH").json()["total"] == 1
    assert stage.get("validation/findings", tool="tflint").json()["items"][0]["rule_id"] == "aws_x"
    page = stage.get("validation/findings", limit=2, offset=1).json()
    assert page["total"] == 6 and len(page["items"]) == 2
    assert stage.get("validation/findings", severity="CRITICAL").status_code == 422
    assert stage.get("validation/findings", tool="rm -rf").status_code == 422
    assert stage.get("validation/findings", limit=1000).status_code == 422


def test_the_report_downloads_as_stored(stage: Stage) -> None:
    stage.generate()
    finished = stage.validate()
    got = stage.get("validation/report")
    assert got.status_code == 200
    assert got.headers["content-type"] == "application/json"
    assert got.headers["content-disposition"] == (
        f'attachment; filename="validation-report-v{stage.version["number"]}.json"'
    )
    assert sha(got.content) == finished.report.sha256
    assert json.loads(got.content)["gate"]["passed"] is True


def test_a_report_that_changed_in_storage_is_not_served(stage: Stage) -> None:
    stage.generate()
    finished = stage.validate()
    stage.s3.objects[finished.report.key] += b" "
    assert stage.get("validation/report").status_code == 409
