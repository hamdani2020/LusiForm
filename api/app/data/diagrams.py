"""Diagram results: one row per diagram job, read for status, downloads and packaging.

`diagram_artifacts` was declared mutable in the foundation schema; the diagram job writes each row
once with its final checks and nothing edits it afterwards, so this repository is insert-only
(`IdRepository`: reads plus a scoped insert). A new job writes a new row, and the newest row is the
current one.
"""

import uuid
from typing import Any

from app.data.base import IdRepository
from app.data.models import DiagramArtifact
from app.enums import CheckStatus


class DiagramArtifactRepository(IdRepository[DiagramArtifact]):
    model = DiagramArtifact

    def add_result(
        self,
        version_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        drawio_key: str,
        drawio_sha256: str,
        svg_key: str,
        svg_sha256: str,
        validation_passed: bool,
        parity_passed: bool,
        mismatches: list[dict[str, Any]],
        validation_problems: list[str],
    ) -> DiagramArtifact:
        return self._add(
            project_version_id=version_id,
            diagram_job_id=job_id,
            drawio_s3_key=drawio_key,
            drawio_sha256=drawio_sha256,
            svg_s3_key=svg_key,
            svg_sha256=svg_sha256,
            validation_status=(
                CheckStatus.PASSED if validation_passed else CheckStatus.FAILED
            ).value,
            parity_status=(CheckStatus.PASSED if parity_passed else CheckStatus.FAILED).value,
            mismatches_json=mismatches,
            validation_problems_json=validation_problems,
        )

    def latest(self, version_id: uuid.UUID) -> DiagramArtifact | None:
        """The newest diagram result of the version, whatever its checks said."""
        stmt = (
            self._scoped()
            .where(DiagramArtifact.project_version_id == version_id)
            .order_by(DiagramArtifact.created_at.desc(), DiagramArtifact.id.desc())
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def latest_passed(self, version_id: uuid.UUID) -> DiagramArtifact | None:
        """The newest result, only if both of its checks passed. An older passing result does not
        count when a newer one failed."""
        row = self.latest(version_id)
        if (
            row is not None
            and row.validation_status == CheckStatus.PASSED.value
            and row.parity_status == CheckStatus.PASSED.value
        ):
            return row
        return None
