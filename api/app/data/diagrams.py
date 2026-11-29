"""Read access to rendered diagrams, for the package and the Handoff summary.

The diagram-and-parity spec writes `diagram_artifacts` and owns their status. This repository only
reads: it answers which diagram, if any, passed both of its checks for a version.
"""

import uuid

from app.data.base import IdRepository
from app.data.models import DiagramArtifact
from app.enums import CheckStatus


class DiagramArtifactRepository(IdRepository[DiagramArtifact]):
    model = DiagramArtifact

    def latest_passed(self, version_id: uuid.UUID) -> DiagramArtifact | None:
        """The newest diagram whose validation and parity checks both passed."""
        stmt = (
            self._scoped()
            .where(
                DiagramArtifact.project_version_id == version_id,
                DiagramArtifact.validation_status == CheckStatus.PASSED.value,
                DiagramArtifact.parity_status == CheckStatus.PASSED.value,
            )
            .order_by(DiagramArtifact.created_at.desc(), DiagramArtifact.id.desc())
            .limit(1)
        )
        return self._session.execute(stmt).scalar_one_or_none()
