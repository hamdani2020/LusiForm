"""Run the four validators on a rendered project and turn their output into results.

Each runner returns a `ToolOutcome`: one `ToolResult` and the findings behind it. A runner never
raises for a tool problem. A timeout, a crash, output it cannot parse, or a tool that cannot start
becomes `status="errored"`, and an errored tool blocks the version (the gate fails closed).

Findings carry only paths that are in the manifest, so nothing from the validator's temp
directories reaches the report. Messages are length-capped. Tool output is data: it is never
executed, and it is not logged.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lusiform_common.validation import (
    CHECKOV,
    MAX_FINDINGS,
    MAX_MESSAGE,
    TERRAFORM_FMT,
    TERRAFORM_VALIDATE,
    TFLINT,
    TOOLS,
    Finding,
    SeverityCounts,
    Status,
    Tool,
    ToolResult,
)

from app import severity as severity_map

_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
_VERSION = re.compile(r"\d+\.\d+\.\d+")
# Only these variables reach a tool. No AWS credentials, no API keys.
_ENV_KEEP = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TF_CLI_CONFIG_FILE",
    "TFLINT_PLUGIN_DIR",
    "VIRTUAL_ENV",
)


@dataclass(frozen=True, slots=True)
class Timeouts:
    fmt: float = 10.0
    validate: float = 30.0
    tflint: float = 20.0
    checkov: float = 30.0


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    result: ToolResult
    findings: list[Finding]


@dataclass(frozen=True, slots=True)
class Completed:
    returncode: int
    stdout: str
    stderr: str


class ToolTimeout(Exception):  # noqa: N818 - domain name
    pass


class ToolCrash(Exception):  # noqa: N818 - domain name
    pass


def tool_env() -> dict[str, str]:
    environment = {name: os.environ[name] for name in _ENV_KEEP if name in os.environ}
    environment.update({"TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "NO_COLOR": "1"})
    return environment


def run(args: list[str], cwd: Path, timeout: float) -> Completed:
    """Run a command with a clean environment; kill its whole process group on a timeout."""
    try:
        process = subprocess.Popen(  # noqa: S603
            args,
            cwd=cwd,
            env=tool_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        raise ToolCrash(type(exc).__name__) from exc
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise ToolTimeout from exc
    return Completed(process.returncode, stdout, stderr)


def detect_versions(cwd: Path) -> dict[str, str]:
    """The installed version of each tool, or an empty string when it cannot be read."""
    commands = {
        TERRAFORM_FMT: ["terraform", "version", "-json"],
        TFLINT: ["tflint", "--version"],
        CHECKOV: ["checkov", "--version"],
    }
    found: dict[str, str] = {}
    for tool, command in commands.items():
        try:
            done = run(command, cwd, 20)
        except (ToolTimeout, ToolCrash):
            found[tool] = ""
            continue
        text = done.stdout
        if tool == TERRAFORM_FMT:
            try:
                text = str(json.loads(done.stdout).get("terraform_version", ""))
            except (json.JSONDecodeError, AttributeError):
                text = ""
        match = _VERSION.search(text)
        found[tool] = match.group(0) if match else ""
    found[TERRAFORM_VALIDATE] = found[TERRAFORM_FMT]
    return found


# -- helpers -----------------------------------------------------------------------------


def _clip(text: str) -> str:
    one_line = " ".join(text.split())
    return (one_line[: MAX_MESSAGE - 1] + "…") if len(one_line) > MAX_MESSAGE else one_line


def _file(path: object, known: Collection[str]) -> str | None:
    """A manifest-relative path, or None. Absolute and temp-dir paths are never passed on."""
    if not isinstance(path, str) or not path:
        return None
    cleaned = path.removeprefix("./").lstrip("/")
    return cleaned if cleaned in known else None


def _line(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


def _counts(findings: list[Finding]) -> SeverityCounts:
    return SeverityCounts(
        HIGH=sum(f.severity == "HIGH" for f in findings),
        MEDIUM=sum(f.severity == "MEDIUM" for f in findings),
        LOW=sum(f.severity == "LOW" for f in findings),
    )


def _errored(tool: Tool, version: str, summary: str, exit_code: int = -1) -> ToolOutcome:
    result = ToolResult(
        tool=tool,
        tool_version=version or "unknown",
        exit_code=exit_code,
        status="errored",
        severity_counts=SeverityCounts(),
        summary=summary,
    )
    return ToolOutcome(result, [])


def _tool_failure(tool: Tool, version: str, exc: Exception, timeout: float) -> ToolOutcome:
    if isinstance(exc, ToolTimeout):
        return _errored(tool, version, f"Timed out after {timeout:g} s.")
    return _errored(tool, version, "The tool could not be run.")


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


# -- terraform fmt -----------------------------------------------------------------------


def run_fmt(project: Path, known: Collection[str], version: str, timeout: float) -> ToolOutcome:
    try:
        done = run(
            ["terraform", "fmt", "-check", "-recursive", "-list=true", "-no-color"],
            project,
            timeout,
        )
    except (ToolTimeout, ToolCrash) as exc:
        return _tool_failure(TERRAFORM_FMT, version, exc, timeout)
    if done.returncode not in (0, 3):
        return _errored(TERRAFORM_FMT, version, "terraform fmt failed to run.", done.returncode)
    findings = [
        Finding(
            tool=TERRAFORM_FMT,
            rule_id="terraform_fmt",
            severity="HIGH",
            message="This file is not formatted. Run terraform fmt.",
            file=_file(name.strip(), known),
        )
        for name in done.stdout.splitlines()
        if name.strip()
    ]
    passed = done.returncode == 0
    result = ToolResult(
        tool=TERRAFORM_FMT,
        tool_version=version or "unknown",
        exit_code=done.returncode,
        status="passed" if passed else "failed",
        severity_counts=_counts(findings),
        summary="All files are formatted."
        if passed
        else f"{_plural(len(findings), 'file')} need formatting.",
    )
    return ToolOutcome(result, findings)


# -- terraform validate ------------------------------------------------------------------


def run_validate(
    project: Path, known: Collection[str], version: str, timeout: float
) -> ToolOutcome:
    """`init -backend=false` (providers from the image's mirror) then `validate -json`."""
    import time

    started = time.monotonic()
    try:
        init = run(
            ["terraform", "init", "-backend=false", "-input=false", "-no-color"], project, timeout
        )
        if init.returncode != 0:
            return _errored(TERRAFORM_VALIDATE, version, "terraform init failed.", init.returncode)
        remaining = max(timeout - (time.monotonic() - started), 1.0)
        done = run(["terraform", "validate", "-json", "-no-color"], project, remaining)
    except (ToolTimeout, ToolCrash) as exc:
        return _tool_failure(TERRAFORM_VALIDATE, version, exc, timeout)
    try:
        data = json.loads(done.stdout)
        diagnostics = data.get("diagnostics", [])
        valid = bool(data["valid"])
    except (json.JSONDecodeError, KeyError, AttributeError, TypeError):
        return _errored(
            TERRAFORM_VALIDATE,
            version,
            "terraform validate gave no usable output.",
            done.returncode,
        )
    findings: list[Finding] = []
    for item in diagnostics:
        if not isinstance(item, Mapping):
            continue
        rng = item.get("range") or {}
        start = rng.get("start") or {}
        is_error = item.get("severity") == "error"
        text = str(item.get("summary", "")) + " " + str(item.get("detail", ""))
        findings.append(
            Finding(
                tool=TERRAFORM_VALIDATE,
                rule_id="terraform_validate",
                severity="HIGH" if is_error else "MEDIUM",
                message=_clip(text) or "terraform validate reported a problem.",
                file=_file(rng.get("filename"), known),
                line=_line(start.get("line")),
            )
        )
    status: Status = "passed" if valid and done.returncode == 0 else "failed"
    counts = _counts(findings)
    result = ToolResult(
        tool=TERRAFORM_VALIDATE,
        tool_version=version or "unknown",
        exit_code=done.returncode,
        status=status,
        severity_counts=counts,
        summary="The configuration is valid."
        if status == "passed"
        else f"{_plural(counts.HIGH, 'error')} found.",
    )
    return ToolOutcome(result, findings)


# -- tflint ------------------------------------------------------------------------------

_TFLINT_SEVERITY = {"error": "HIGH", "warning": "MEDIUM", "notice": "LOW"}


def run_tflint(
    project: Path, config: Path, known: Collection[str], version: str, timeout: float
) -> ToolOutcome:
    command = [
        "tflint",
        "--config",
        str(config),
        "--chdir",
        str(project),
        "--recursive",
        "--call-module-type=local",
        "--format",
        "json",
    ]
    try:
        done = run(command, project, timeout)
    except (ToolTimeout, ToolCrash) as exc:
        return _tool_failure(TFLINT, version, exc, timeout)
    try:
        data = json.loads(done.stdout)
        issues = data["issues"]
        errors = data["errors"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return _errored(TFLINT, version, "tflint gave no usable output.", done.returncode)
    if errors:
        return _errored(TFLINT, version, "tflint could not check the project.", done.returncode)
    findings: list[Finding] = []
    for issue in issues:
        rule = issue.get("rule") or {}
        rng = issue.get("range") or {}
        start = rng.get("start") or {}
        findings.append(
            Finding(
                tool=TFLINT,
                rule_id=str(rule.get("name") or "tflint")[:100],
                severity=_TFLINT_SEVERITY.get(str(rule.get("severity")), "HIGH"),  # type: ignore[arg-type]
                message=_clip(str(issue.get("message", ""))) or "tflint reported a problem.",
                file=_file(rng.get("filename"), known),
                line=_line(start.get("line")),
            )
        )
    counts = _counts(findings)
    failed = counts.HIGH > 0
    result = ToolResult(
        tool=TFLINT,
        tool_version=version or "unknown",
        exit_code=done.returncode,
        status="failed" if failed else "passed",
        severity_counts=counts,
        summary=f"{_plural(counts.HIGH, 'error')}, {_plural(counts.MEDIUM, 'warning')}, "
        f"{_plural(counts.LOW, 'notice')}.",
    )
    return ToolOutcome(result, findings)


# -- checkov -----------------------------------------------------------------------------


def run_checkov(
    project: Path,
    known: Collection[str],
    version: str,
    timeout: float,
    severities: severity_map.SeverityMap,
) -> ToolOutcome:
    command = [
        "checkov",
        "-d",
        str(project),
        "--framework",
        "terraform",
        "--skip-download",
        "--compact",
        "-o",
        "json",
    ]
    try:
        done = run(command, project, timeout)
    except (ToolTimeout, ToolCrash) as exc:
        return _tool_failure(CHECKOV, version, exc, timeout)
    if done.returncode not in (0, 1):
        return _errored(CHECKOV, version, "checkov failed to run.", done.returncode)
    try:
        data = json.loads(done.stdout)
        report = (
            next(r for r in data if r.get("check_type") == "terraform")
            if isinstance(data, list)
            else data
        )
        failed_checks = report["results"]["failed_checks"]
        parsing_errors = int(report["summary"].get("parsing_errors", 0))
    except (json.JSONDecodeError, KeyError, TypeError, StopIteration, ValueError):
        return _errored(CHECKOV, version, "checkov gave no usable output.", done.returncode)
    if parsing_errors:
        return _errored(CHECKOV, version, "checkov could not parse the project.", done.returncode)
    findings: list[Finding] = []
    for check in failed_checks:
        check_id = str(check.get("check_id", ""))
        if not check_id:
            return _errored(CHECKOV, version, "checkov gave no usable output.", done.returncode)
        line_range = check.get("file_line_range") or [None]
        name = str(check.get("check_name", "")) or check_id
        resource = str(check.get("resource", ""))
        findings.append(
            Finding(
                tool=CHECKOV,
                rule_id=check_id[:100],
                severity=severities.severity(check_id),  # type: ignore[arg-type]
                message=_clip(f"{name} ({resource})" if resource else name),
                file=_file(check.get("file_path"), known),
                line=_line(line_range[0]),
            )
        )
    counts = _counts(findings)
    result = ToolResult(
        tool=CHECKOV,
        tool_version=version or "unknown",
        exit_code=done.returncode,
        status="failed" if counts.HIGH else "passed",
        severity_counts=counts,
        summary=f"{_plural(counts.HIGH, 'high-severity finding')}, "
        f"{counts.MEDIUM} medium, {counts.LOW} low.",
    )
    return ToolOutcome(result, findings)


# -- all four ----------------------------------------------------------------------------


def sort_findings(findings: list[Finding]) -> list[Finding]:
    order = {tool: i for i, tool in enumerate(TOOLS)}
    return sorted(
        findings,
        key=lambda f: (
            order[f.tool],
            _RANK[f.severity],
            f.file or "",
            f.line or 0,
            f.rule_id,
            f.message,
        ),
    )


def run_all(
    files: Mapping[str, bytes],
    *,
    template_dir: Path,
    versions: Mapping[str, str],
    timeouts: Timeouts,
    severities: severity_map.SeverityMap,
) -> tuple[list[ToolResult], list[Finding], bool]:
    """Write the project to two temp directories and run the four tools at the same time.

    `terraform init` writes `.terraform/` into its directory, so validate gets its own copy and
    the other three read an untouched one. Returns the four results in `TOOLS` order, the
    sorted findings (capped at `MAX_FINDINGS`) and whether any were dropped.
    """
    known = set(files)
    with tempfile.TemporaryDirectory(prefix="lusiform-validate-") as tmp:
        root = Path(tmp)
        clean, initialised = root / "clean", root / "init"
        for base in (clean, initialised):
            for path, content in files.items():
                target = base / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        config = template_dir / "tflint.hcl"
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {
                TERRAFORM_FMT: pool.submit(
                    run_fmt, clean, known, versions[TERRAFORM_FMT], timeouts.fmt
                ),
                TERRAFORM_VALIDATE: pool.submit(
                    run_validate,
                    initialised,
                    known,
                    versions[TERRAFORM_VALIDATE],
                    timeouts.validate,
                ),
                TFLINT: pool.submit(
                    run_tflint, clean, config, known, versions[TFLINT], timeouts.tflint
                ),
                CHECKOV: pool.submit(
                    run_checkov, clean, known, versions[CHECKOV], timeouts.checkov, severities
                ),
            }
            outcomes = {tool: future.result() for tool, future in futures.items()}
        shutil.rmtree(root, ignore_errors=True)
    results = [outcomes[tool].result for tool in TOOLS]
    findings = sort_findings([f for tool in TOOLS for f in outcomes[tool].findings])
    truncated = len(findings) > MAX_FINDINGS
    return results, findings[:MAX_FINDINGS], truncated


def result_for(results: list[ToolResult], tool: str) -> ToolResult:
    return next(r for r in results if r.tool == tool)


def as_dict(model: Any) -> dict[str, Any]:
    return dict(model.model_dump(mode="json"))
