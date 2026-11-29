"""The package job: a deterministic base package, built only for a version that passed the gate."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from typing import Any

import pytest
from lusiform_common.messages import (
    PackageFailed,
    PackageJob,
    PackageStarted,
    PackageSucceeded,
    StoredObject,
    ValidateJob,
    artifact_prefix,
    base_package_key,
)
from lusiform_common.packaging import UnsafeEntry, build_zip, read_zip
from lusiform_common.validation import (
    TOOLS,
    ReportGate,
    SeverityCounts,
    ToolResult,
    ValidationReport,
    terraform_gate,
)

from app.generation import GenerationHandler
from app.jobs import Job, RetryLater
from app.packaging import PackageHandler
from app.validation.handler import ValidationHandler  # noqa: F401 - same wiring as production
from tests.test_generation import FakeResults, make_job, settings
from tests.test_generation import envelope as generate_envelope
from tests.test_validation import RESULTS_URL, Store, client_error


def results(failing: str | None = None) -> list[ToolResult]:
    return [
        ToolResult(
            tool=tool,  # type: ignore[arg-type]
            tool_version="1.0.0",
            exit_code=0,
            status="failed" if tool == failing else "passed",
            severity_counts=SeverityCounts(HIGH=1 if tool == failing else 0),
            summary="ok",
        )
        for tool in TOOLS
    ]


def prepared(
    store: Store, *, failing: str | None = None, project_name: str | None = None
) -> PackageJob:
    """A generated project in `store`, a validation report for it, and the package job."""
    generate = make_job("minimum")
    if project_name is not None:
        generate = generate.model_copy(
            update={"display": generate.display.model_copy(update={"project_name": project_name})}
        )
    GenerationHandler(settings(), store, FakeResults(), RESULTS_URL)(generate_envelope(generate))
    prefix = artifact_prefix(generate.partner_id, generate.project_id, generate.version_number)
    manifest = store.objects[f"{prefix}manifest.json"]
    manifest_sha = hashlib.sha256(manifest).hexdigest()
    validate = ValidateJob(
        job_id=uuid.uuid4(),
        partner_id=generate.partner_id,
        project_id=generate.project_id,
        version_id=generate.version_id,
        version_number=generate.version_number,
        template="startup",
        template_version="1.0.0",
        manifest_sha256=manifest_sha,
    )
    run = results(failing)
    gate = terraform_gate(run)
    report = ValidationReport(
        schema="lusiform.validation-report/1",
        template="startup",
        template_version="1.0.0",
        manifest_sha256=manifest_sha,
        gate=ReportGate(passed=gate.passed, reasons=list(gate.reasons)),
        results=run,
        findings=[],
        findings_truncated=False,
    )
    body = (
        json.dumps(report.model_dump(mode="json", by_alias=True), sort_keys=True) + "\n"
    ).encode()
    key = f"{prefix}validation/{validate.job_id}/validation-report.json"
    store.objects[key] = body
    return PackageJob(
        job_id=uuid.uuid4(),
        partner_id=generate.partner_id,
        project_id=generate.project_id,
        version_id=generate.version_id,
        version_number=generate.version_number,
        manifest_sha256=manifest_sha,
        report=StoredObject(key=key, sha256=hashlib.sha256(body).hexdigest()),
    )


def envelope(job: PackageJob, receive_count: int = 1) -> Job:
    return Job(
        type="package",
        job_id=job.job_id,
        payload=json.loads(job.model_dump_json()),
        receive_count=receive_count,
    )


def handler(store: Store, **overrides: Any) -> tuple[PackageHandler, FakeResults]:
    out = FakeResults()
    return PackageHandler(settings(**overrides), store, out, RESULTS_URL), out


def run(store: Store, job: PackageJob) -> tuple[Any, ...]:
    h, out = handler(store)
    h(envelope(job))
    return tuple(out.messages())


# --- the zip ---------------------------------------------------------------------------------


def test_the_same_entries_give_the_same_bytes_whatever_their_order() -> None:
    entries = {"b/two.tf": b"two\n" * 500, "a.tf": b"one\n", "terraform/x": b""}
    first = build_zip(entries)
    second = build_zip(dict(reversed(list(entries.items()))))
    assert first == second
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest()


def test_entries_have_fixed_timestamps_permissions_and_compression() -> None:
    body = build_zip({"a.tf": b"x" * 100, "dir/b.tf": b"y"})
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        for info in zf.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.external_attr >> 16 == 0o644
            assert info.compress_type == zipfile.ZIP_DEFLATED
            assert info.create_system == 3
            assert info.extra == b""
        assert [i.filename for i in zf.infolist()] == ["a.tf", "dir/b.tf"]


@pytest.mark.parametrize(
    "name", ["../x", "/abs", "a/../b", "a//b", "./a", "a\\b", "", "a\x00b", "dir/", "a/./b"]
)
def test_an_entry_name_that_could_escape_is_refused(name: str) -> None:
    with pytest.raises(UnsafeEntry):
        build_zip({name: b"x"})


def test_reading_back_returns_the_entries() -> None:
    entries = {"a.tf": b"1", "m/b.tf": b"2"}
    assert read_zip(build_zip(entries)) == entries


# --- the job ---------------------------------------------------------------------------------


def test_builds_the_package_with_project_manifest_and_report() -> None:
    store = Store()
    job = prepared(store)
    started, done = run(store, job)
    assert isinstance(started, PackageStarted) and isinstance(done, PackageSucceeded)

    key = base_package_key(job.partner_id, job.project_id, job.version_number)
    assert done.package.key == key
    body = store.objects[key]
    assert hashlib.sha256(body).hexdigest() == done.package.sha256
    assert done.size_bytes == len(body)

    entries = read_zip(body)
    prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
    assert entries["manifest.json"] == store.objects[f"{prefix}manifest.json"]
    assert entries["validation-report.json"] == store.objects[job.report.key]
    project = {k for k in entries if k.startswith("terraform/")}
    assert "terraform/main.tf" in project and "terraform/README.md" in project
    assert set(entries) == project | {"manifest.json", "validation-report.json"}
    for path in project:
        assert entries[path] == store.objects[f"{prefix}{path}"]


def test_two_builds_of_the_same_version_are_byte_identical() -> None:
    store = Store()
    job = prepared(store)
    run(store, job)
    key = base_package_key(job.partner_id, job.project_id, job.version_number)
    first = store.objects.pop(key)
    second_job = job.model_copy(update={"job_id": uuid.uuid4()})
    run(store, second_job)
    assert store.objects[key] == first


def test_the_name_and_entries_hold_no_user_text() -> None:
    store = Store()
    job = prepared(store, project_name="Acme ../../etc/passwd; rm -rf <b>")
    _, done = run(store, job)
    assert (
        done.package.key
        == f"{job.partner_id}/{job.project_id}/v{job.version_number}/packages/base.zip"
    )
    for name in read_zip(store.objects[done.package.key]):
        assert "acme" not in name.lower() and ".." not in name and "rm" not in name.split("/")


def test_a_report_that_does_not_pass_the_gate_is_refused_even_when_asked() -> None:
    store = Store()
    job = prepared(store, failing="checkov")
    *_, failed = run(store, job)
    assert isinstance(failed, PackageFailed) and failed.code == "gate_not_passed"
    key = base_package_key(job.partner_id, job.project_id, job.version_number)
    assert key not in store.objects


def test_a_tampered_file_manifest_or_report_stops_the_job() -> None:
    for what, code in (
        ("file", "files_modified"),
        ("manifest", "manifest_mismatch"),
        ("report", "report_mismatch"),
    ):
        store = Store()
        job = prepared(store)
        prefix = artifact_prefix(job.partner_id, job.project_id, job.version_number)
        target = {
            "file": f"{prefix}terraform/main.tf",
            "manifest": f"{prefix}manifest.json",
            "report": job.report.key,
        }[what]
        store.objects[target] += b"\n# changed\n"
        *_, failed = run(store, job)
        assert isinstance(failed, PackageFailed) and failed.code == code, what
        assert (
            base_package_key(job.partner_id, job.project_id, job.version_number)
            not in store.objects
        )


def test_a_report_for_other_files_is_refused() -> None:
    store = Store()
    job = prepared(store)
    other = job.model_copy(
        update={
            "report": StoredObject(
                key=f"{job.partner_id}/other/v1/validation/x/r.json", sha256="0" * 64
            )
        }
    )
    *_, failed = run(store, other)
    assert isinstance(failed, PackageFailed) and failed.code == "report_mismatch"


def test_throttled_storage_is_retried() -> None:
    store = Store()
    job = prepared(store)
    store.get_failures = [client_error("SlowDown", 503)]
    h, _ = handler(store)
    with pytest.raises(RetryLater):
        h(envelope(job))
