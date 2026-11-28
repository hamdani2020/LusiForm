"""Template catalog reads for the UI. The catalog is platform-global and read-only here."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import ApiSettings, get_settings
from app.context import RequestContext
from app.data.database import Database
from app.deps import get_database, get_request_context
from app.routers.versions import TEMPLATE_ID

router = APIRouter(prefix="/api/templates", dependencies=[Depends(get_request_context)])


@router.get("/startup/current/schema")
def current_schema(
    ctx: Annotated[RequestContext, Depends(get_request_context)],
    db: Annotated[Database, Depends(get_database)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> dict[str, Any]:
    """The parameter schema of the template version a new project version would use."""
    with db.tenant(ctx) as repos:
        template = repos.templates.newest(TEMPLATE_ID, settings.allowed_template_statuses)
        if template is None:
            raise HTTPException(
                status_code=409,
                detail="No template version is available for use in this environment",
            )
        return {
            "template_version": template.version,
            "status": template.status,
            "schema": template.schema_json,
        }
