"""Repositories for validation results: one run per tool per validation job, and its findings.

Both are insert-only (`TenantRepository`): a validation result is a record of what a tool said
about a version's files at that time, so it is never edited. A re-validation writes new rows, and
the latest job's rows are the current ones. Every query goes through `_scoped()`, so another
partner's rows are never visible.
"""

import uuid
from collections.abc import Mapping, Sequence

from lusiform_common.validation import TOOLS, Finding, ToolResult
from sqlalchemy import case, func, select

from app.data.base import IdRepository, TenantRepository
from app.data.models import ValidationFinding, ValidationRun

_SEVERITY_ORDER = case(
    (ValidationFinding.severity == "HIGH", 0),
    (ValidationFinding.severity == "MEDIUM", 1),
    else_=2,
)


class ValidationRunRepository(IdRepository[ValidationRun]):
    model = ValidationRun

    def record(
        self, version_id: uuid.UUID, job_id: uuid.UUID, results: Sequence[ToolResult]
    ) -> dict[str, ValidationRun]:
        """Store one row per tool for a validation job. Returns them by tool name."""
        rows: dict[str, ValidationRun] = {}
        for result in results:
            rows[result.tool] = self._add(
                project_version_id=version_id,
                validation_job_id=job_id,
                tool=result.tool,
                tool_version=result.tool_version,
                exit_code=result.exit_code,
                status=result.status,
                severity_counts_json=result.severity_counts.model_dump(),
                summary=result.summary,
            )
        return rows

    def latest_job_id(self, version_id: uuid.UUID) -> uuid.UUID | None:
        """The validation job whose runs are current for the version."""
        stmt = (
            self._scoped()
            .where(
                ValidationRun.project_version_id == version_id,
                ValidationRun.validation_job_id.is_not(None),
            )
            .order_by(ValidationRun.created_at.desc(), ValidationRun.id.desc())
            .limit(1)
        )
        row = self._session.execute(stmt).scalar_one_or_none()
        return None if row is None else row.validation_job_id

    def for_job(self, version_id: uuid.UUID, job_id: uuid.UUID) -> list[ValidationRun]:
        """The job's runs in the fixed tool order."""
        rows = self._session.execute(
            self._scoped().where(
                ValidationRun.project_version_id == version_id,
                ValidationRun.validation_job_id == job_id,
            )
        ).scalars()
        order = {tool: i for i, tool in enumerate(TOOLS)}
        return sorted(rows, key=lambda r: order.get(r.tool, len(order)))


class ValidationFindingRepository(TenantRepository[ValidationFinding]):
    model = ValidationFinding

    def add_many(
        self,
        version_id: uuid.UUID,
        runs: Mapping[str, ValidationRun],
        findings: Sequence[Finding],
    ) -> int:
        """Store findings under the run of their tool. A finding for a tool with no run is
        skipped (the API recorded no run for it, so there is nothing to attach it to)."""
        count = 0
        for finding in findings:
            run = runs.get(finding.tool)
            if run is None:
                continue
            self._add(
                project_version_id=version_id,
                run_id=run.id,
                tool=finding.tool,
                rule_id=finding.rule_id,
                severity=finding.severity,
                message=finding.message,
                file=finding.file,
                line=finding.line,
            )
            count += 1
        return count

    def list_for_runs(
        self,
        version_id: uuid.UUID,
        run_ids: Sequence[uuid.UUID],
        *,
        tool: str | None = None,
        severity: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ValidationFinding], int]:
        """Findings of the given runs, most severe first, and the total before paging."""
        if not run_ids:
            return [], 0
        base = self._scoped().where(
            ValidationFinding.project_version_id == version_id,
            ValidationFinding.run_id.in_(list(run_ids)),
        )
        if tool is not None:
            base = base.where(ValidationFinding.tool == tool)
        if severity is not None:
            base = base.where(ValidationFinding.severity == severity)
        total = self._session.execute(
            select(func.count()).select_from(base.subquery())
        ).scalar_one()
        rows = self._session.execute(
            base.order_by(
                _SEVERITY_ORDER,
                ValidationFinding.tool,
                ValidationFinding.file,
                ValidationFinding.line,
                ValidationFinding.rule_id,
                ValidationFinding.id,
            )
            .limit(limit)
            .offset(offset)
        ).scalars()
        return list(rows), int(total)
