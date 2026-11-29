"""The validation handler and the tool runners.

Most tests use a fake runner and fake storage, so they run anywhere. The `real_tools` tests run
Terraform, tflint and Checkov for real and need the validator image (provider mirror, no
network); they are skipped elsewhere. Run them with:

    docker compose run --rm --no-deps validator uv run pytest tests/test_validation.py
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from lusiform_common.messages import (
    ValidateJob,
    ValidationFailed,
    ValidationFinished,
    ValidationStarted,
    artifact_prefix,
)
from lusiform_common.validation import (
    TOOLS,
    Finding,
    SeverityCounts,
    ToolResult,
    terraform_gate,
)

from app import severity as severity_map
from app.config import WorkerSettings
from app.generation import GenerationHandler
from app.jobs import Job, LeaveOnQueue, RetryLater
from app.validation import tools
from app.validation.handler import ValidationHandler, build_report
from tests.templates_support import TEMPLATES_ROOT, VERSION_DIR
from tests.test_generation import FakeResults, make_job
from tests.test_generation import envelope as generate_envelope

RESULTS_URL = "http://localstack:4566/queue/lusiform-results-local"
PINS = json.loads((VERSION_DIR / "template.json").read_text())["tools"]
GOOD_VERSIONS = {
    "terraform_fmt": PINS["terraform"],
    "terraform_validate": PINS["terraform"],
    "tflint": PINS["tflint"],
    "checkov": PINS["checkov"],
}


def client_error(code: str, status: int) -> ClientError:
    response: Any = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(response, "GetObject")


class Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, _n: int = -1) -> bytes:
        return self._data


class Store:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.get_failures: list[Exception] = []

    def put_object(self, **kwargs: Any) -> None:
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_object(self, **kwargs: Any) -> Any:
        if self.get_failures:
            raise self.get_failures.pop(0)
        key = kwargs["Key"]
        if key not in self.objects:
            raise client_error("NoSuchKey", 404)

        return {"Body": Body(self.objects[key])}


def settings(**overrides: Any) -> WorkerSettings:
    values: dict[str, Any] = {
        "job_queue_url": "http://x/validation",
        "artifact_bucket": "artifacts",
        "templates_dir": TEMPLATES_ROOT,
        "retry_backoff_seconds": 10,
        "worker_role": "validator",
    }
    values.update(overrides)
    return WorkerSettings(**values)


def passing_results() -> list[ToolResult]:
    return [
        ToolResult(
            tool=tool,  # type: ignore[arg-type]
            tool_version="1.0.0",
            exit_code=0,
            status="passed",
            severity_counts=SeverityCounts(),
            summary="ok",
        )
        for tool in TOOLS
    ]


def generated(store: Store) -> ValidateJob:
    """Generate a real project into `store` and return the validate job for it."""
    results = FakeResults()
    generate = make_job("minimum")
    GenerationHandler(settings(), store, results, RESULTS_URL)(generate_envelope(generate))
    prefix = artifact_prefix(generate.partner_id, generate.project_id, generate.version_number)
    manifest = store.objects[f"{prefix}manifest.json"]
    return ValidateJob(
        job_id=uuid.uuid4(),
        partner_id=generate.partner_id,
        project_id=generate.project_id,
        version_id=generate.version_id,
        version_number=generate.version_number,
        template="startup",
        template_version="1.0.0",
        manifest_sha256=hashlib.sha256(manifest).hexdigest(),
    )


def envelope(job: ValidateJob, receive_count: int = 1) -> Job:
    return Job(
        type="validate",
        job_id=job.job_id,
        payload=json.loads(job.model_dump_json()),
        receive_count=receive_count,
    )


class FakeRunner:
    def __init__(self, results: list[ToolResult] | None = None) -> None:
        self.calls = 0
        self.results = results or passing_results()
        self.files: dict[str, bytes] = {}

    def __call__(self, files: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.files = dict(files)
        return self.results, [], False


def make_handler(
    store: Store,
    runner: FakeRunner | None = None,
    versions: dict[str, str] | None = None,
    **kw: Any,
) -> tuple[ValidationHandler, FakeResults, FakeRunner]:
    results, runner = FakeResults(), runner or FakeRunner()
    handler = ValidationHandler(
        settings(**kw),
        store,
        results,
        RESULTS_URL,
        runner=runner,
        version_detector=lambda _cwd: versions or GOOD_VERSIONS,
    )
    return handler, results, runner


# --- the handler -----------------------------------------------------------------------


def test_validates_the_stored_files_and_writes_a_report() -> None:
    store = Store()
    job = generated(store)
    handler, results, runner = make_handler(store)
    handler(envelope(job))

    started, finished = results.messages()
    assert isinstance(started, ValidationStarted)
    assert isinstance(finished, ValidationFinished)
    assert runner.calls == 1 and "main.tf" in runner.files
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    assert finished.report.key == f"{prefix}validation/{job.job_id}/validation-report.json"
    report_bytes = store.objects[finished.report.key]
    assert hashlib.sha256(report_bytes).hexdigest() == finished.report.sha256
    report = json.loads(report_bytes)
    assert report["gate"]["passed"] is True
    assert [r["tool"] for r in report["results"]] == [r.tool for r in passing_results()]


def test_the_report_is_deterministic_and_has_no_timestamps() -> None:
    job = generated(Store())
    first = build_report(job, passing_results(), [], False)
    second = build_report(job, passing_results(), [], False)
    assert first == second
    text = first.decode()
    assert "duration" not in text and "timestamp" not in text and "created" not in text


def test_the_report_carries_the_same_gate_the_api_will_compute() -> None:
    job = generated(Store())
    failing = passing_results()
    failing[3] = failing[3].model_copy(
        update={"status": "failed", "severity_counts": SeverityCounts(HIGH=2)}
    )
    report = json.loads(build_report(job, failing, [], False))
    assert report["gate"]["passed"] is terraform_gate(failing).passed is False


def test_a_file_that_differs_from_the_manifest_is_never_validated() -> None:
    store = Store()
    job = generated(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    store.objects[f"{prefix}terraform/main.tf"] += b"\n# tampered\n"
    handler, results, runner = make_handler(store)
    handler(envelope(job))

    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "files_modified"
    assert runner.calls == 0
    assert not any("validation/" in key for key in store.objects)


def test_a_manifest_that_does_not_match_the_recorded_hash_is_refused() -> None:
    store = Store()
    job = generated(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    store.objects[f"{prefix}manifest.json"] += b" "
    handler, results, runner = make_handler(store)
    handler(envelope(job))
    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "manifest_mismatch"
    assert runner.calls == 0


def test_a_missing_file_fails_the_job() -> None:
    store = Store()
    job = generated(store)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    del store.objects[f"{prefix}terraform/main.tf"]
    handler, results, _ = make_handler(store)
    handler(envelope(job))
    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "files_missing"


@pytest.mark.parametrize("tool", ["terraform_fmt", "tflint", "checkov"])
def test_a_tool_at_the_wrong_version_fails_the_job(tool: str) -> None:
    store = Store()
    job = generated(store)
    handler, results, runner = make_handler(store, versions={**GOOD_VERSIONS, tool: "0.0.1"})
    handler(envelope(job))
    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "tool_version_mismatch"
    assert runner.calls == 0


def test_a_malformed_payload_is_reported() -> None:
    handler, results, _ = make_handler(Store())
    handler(Job(type="validate", job_id=uuid.uuid4(), payload={"nope": 1}, receive_count=1))
    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "invalid_job"


def test_storage_throttling_is_retried_then_given_up_on_the_last_attempt() -> None:
    throttle = client_error("SlowDown", 503)
    store = Store()
    job = generated(store)
    store.get_failures = [throttle]
    handler, results, _ = make_handler(store)
    with pytest.raises(RetryLater) as retry:
        handler(envelope(job, receive_count=1))
    assert retry.value.delay_seconds == 10

    store.get_failures = [throttle]
    handler, results, _ = make_handler(store)
    with pytest.raises(LeaveOnQueue):
        handler(envelope(job, receive_count=3))
    failed = results.messages()[-1]
    assert isinstance(failed, ValidationFailed) and failed.code == "storage_unavailable"


# --- the tool runners ------------------------------------------------------------------


def test_tools_get_no_aws_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "BC_API_KEY", "AWS_PROFILE"):
        monkeypatch.setenv(name, "secret")
    environment = tools.tool_env()
    assert not [name for name in environment if name.startswith(("AWS_", "BC_"))]
    assert "secret" not in environment.values()


def test_a_tool_that_overruns_is_killed_and_reported_errored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started = time.monotonic()
    with pytest.raises(tools.ToolTimeout):
        tools.run(["sleep", "30"], tmp_path, 0.3)
    assert time.monotonic() - started < 5

    def timeout(*_a: Any, **_k: Any) -> Any:
        raise tools.ToolTimeout

    monkeypatch.setattr(tools, "run", timeout)
    for outcome in (
        tools.run_fmt(tmp_path, set(), "1.10.5", 10),
        tools.run_validate(tmp_path, set(), "1.10.5", 30),
        tools.run_tflint(tmp_path, tmp_path / "c.hcl", set(), "0.54.0", 20),
        tools.run_checkov(tmp_path, set(), "3.4.3", 30, severity_map.load()),
    ):
        assert outcome.result.status == "errored"
        assert "Timed out" in outcome.result.summary
    assert terraform_gate([o for o in [outcome.result]]).passed is False


def canned(monkeypatch: pytest.MonkeyPatch, stdout: str, code: int = 0) -> None:
    monkeypatch.setattr(tools, "run", lambda *_a, **_k: tools.Completed(code, stdout, ""))


def test_tflint_errors_fail_but_warnings_do_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def issue(severity: str) -> dict[str, Any]:
        return {
            "rule": {"name": "aws_x", "severity": severity},
            "message": "bad",
            "range": {"filename": "main.tf", "start": {"line": 3}},
        }

    known = {"main.tf"}
    canned(
        monkeypatch, json.dumps({"issues": [issue("warning"), issue("notice")], "errors": []}), 2
    )
    outcome = tools.run_tflint(tmp_path, tmp_path, known, "0.54.0", 20)
    assert outcome.result.status == "passed"
    assert outcome.result.severity_counts == SeverityCounts(HIGH=0, MEDIUM=1, LOW=1)

    canned(monkeypatch, json.dumps({"issues": [issue("error")], "errors": []}), 2)
    outcome = tools.run_tflint(tmp_path, tmp_path, known, "0.54.0", 20)
    assert outcome.result.status == "failed" and outcome.findings[0].file == "main.tf"

    canned(monkeypatch, json.dumps({"issues": [], "errors": [{"message": "x"}]}), 1)
    assert tools.run_tflint(tmp_path, tmp_path, known, "0.54.0", 20).result.status == "errored"
    canned(monkeypatch, "not json", 1)
    assert tools.run_tflint(tmp_path, tmp_path, known, "0.54.0", 20).result.status == "errored"


def checkov_output(*check_ids: str, parsing_errors: int = 0) -> str:
    return json.dumps(
        {
            "check_type": "terraform",
            "summary": {"parsing_errors": parsing_errors},
            "results": {
                "failed_checks": [
                    {
                        "check_id": check_id,
                        "check_name": "name",
                        "resource": "aws_x.y",
                        "file_path": "/main.tf",
                        "file_line_range": [4, 9],
                    }
                    for check_id in check_ids
                ]
            },
        }
    )


def test_checkov_severity_comes_from_the_map_and_unknown_checks_are_high(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    severities = severity_map.load()
    low = next(c for c, s in severities.checks.items() if s == "LOW")
    canned(monkeypatch, checkov_output(low), 1)
    outcome = tools.run_checkov(tmp_path, {"main.tf"}, "3.4.3", 30, severities)
    assert outcome.result.status == "passed" and outcome.result.severity_counts.LOW == 1
    assert outcome.findings[0].file == "main.tf" and outcome.findings[0].line == 4

    canned(monkeypatch, checkov_output("CKV_FAKE_9999"), 1)
    outcome = tools.run_checkov(tmp_path, {"main.tf"}, "3.4.3", 30, severities)
    assert outcome.result.status == "failed" and outcome.findings[0].severity == "HIGH"


def test_checkov_parse_errors_and_bad_output_are_errored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    severities = severity_map.load()
    canned(monkeypatch, checkov_output(parsing_errors=1), 0)
    assert tools.run_checkov(tmp_path, set(), "3.4.3", 30, severities).result.status == "errored"
    canned(monkeypatch, "garbage", 0)
    assert tools.run_checkov(tmp_path, set(), "3.4.3", 30, severities).result.status == "errored"
    canned(monkeypatch, checkov_output(), 2)
    assert tools.run_checkov(tmp_path, set(), "3.4.3", 30, severities).result.status == "errored"


def test_findings_name_only_manifest_files_and_sort_deterministically(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    canned(monkeypatch, "/scratch/clean/main.tf\nmodules/a/main.tf\n", 3)
    outcome = tools.run_fmt(tmp_path, {"modules/a/main.tf"}, "1.10.5", 10)
    assert [f.file for f in outcome.findings] == [None, "modules/a/main.tf"]

    one = Finding(tool="checkov", rule_id="B", severity="LOW", message="m", file="a.tf", line=2)
    two = Finding(tool="checkov", rule_id="A", severity="HIGH", message="m", file="z.tf", line=1)
    three = Finding(tool="tflint", rule_id="C", severity="HIGH", message="m")
    assert tools.sort_findings([one, two, three]) == tools.sort_findings([three, two, one])
    assert tools.sort_findings([one, two, three])[0].tool == "tflint"


# --- real tools (validator image only) -------------------------------------------------

real_tools = pytest.mark.skipif(
    os.environ.get("WORKER_ROLE") != "validator" or shutil.which("checkov") is None,
    reason="needs the validator image (provider mirror, no network)",
)


def render_files(fixture: str = "az2") -> dict[str, bytes]:
    store = Store()
    results = FakeResults()
    job = make_job(fixture)
    GenerationHandler(settings(), store, results, RESULTS_URL)(generate_envelope(job))
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    return {
        key.removeprefix(f"{prefix}terraform/"): body
        for key, body in store.objects.items()
        if key.startswith(f"{prefix}terraform/")
    }


def run_real(files: dict[str, bytes]) -> tuple[list[ToolResult], list[Finding], bool]:
    versions = tools.detect_versions(Path(tempfile.gettempdir()))
    return tools.run_all(
        files,
        template_dir=VERSION_DIR,
        versions=versions,
        timeouts=tools.Timeouts(),
        severities=severity_map.for_checkov(PINS["checkov"]),
    )


@real_tools
def test_real_tools_report_the_pinned_versions() -> None:
    versions = tools.detect_versions(Path(tempfile.gettempdir()))
    assert versions == GOOD_VERSIONS


@real_tools
def test_real_a_known_good_project_passes_the_gate_within_40_seconds() -> None:
    files = render_files("az2")
    started = time.monotonic()
    results, findings, _ = run_real(files)
    elapsed = time.monotonic() - started
    assert [r.tool for r in results] == list(TOOLS)
    assert all(r.status == "passed" for r in results), [
        (r.tool, r.status, r.summary) for r in results
    ]
    assert terraform_gate(results).passed
    assert not [f for f in findings if f.severity == "HIGH"]
    assert elapsed < 40, f"validation took {elapsed:.1f}s"


@real_tools
def test_real_a_project_with_high_severity_findings_is_blocked() -> None:
    files = render_files("minimum")
    files["insecure.tf"] = (VERSION_DIR / "fixtures" / "insecure" / "main.tf").read_bytes()
    results, findings, _ = run_real(files)
    checkov = tools.result_for(results, "checkov")
    assert checkov.status == "failed" and checkov.severity_counts.HIGH > 0
    assert not terraform_gate(results).passed
    assert any(f.file == "insecure.tf" for f in findings)


@real_tools
def test_real_an_unformatted_file_fails_fmt() -> None:
    files = render_files("minimum")
    files["main.tf"] = files["main.tf"].replace(b" = ", b"=", 1)
    results, findings, _ = run_real(files)
    assert tools.result_for(results, "terraform_fmt").status == "failed"
    assert any(f.tool == "terraform_fmt" and f.file == "main.tf" for f in findings)
    assert not terraform_gate(results).passed


@real_tools
def test_real_there_is_no_outbound_network() -> None:
    import urllib.error
    import urllib.request

    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen("https://registry.terraform.io", timeout=5)  # noqa: S310


def test_the_image_mirrors_the_provider_version_in_the_templates_lock_file() -> None:
    import re

    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    lock = (VERSION_DIR / "tests" / ".terraform.lock.hcl").read_text()
    in_image = re.search(r"ARG AWS_PROVIDER_VERSION=(\S+)", dockerfile)
    in_lock = re.search(
        r'provider "registry.terraform.io/hashicorp/aws" \{\s+version\s+= "([^"]+)"', lock
    )
    assert in_image and in_lock
    assert in_image.group(1) == in_lock.group(1)


def test_the_tflint_ruleset_pin_matches_across_image_template_and_config() -> None:
    import re

    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    config = (VERSION_DIR / "tflint.hcl").read_text()
    in_image = re.search(r"ARG TFLINT_RULESET_AWS_VERSION=(\S+)", dockerfile)
    in_config = re.search(r'version\s+= "([^"]+)"', config)
    assert in_image and in_config
    assert in_image.group(1) == in_config.group(1) == PINS["tflint_ruleset_aws"]
