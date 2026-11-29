"""FastAPI app factory. All routes live under `/api`."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from lusiform_common import configure_logging

from app.config import ApiSettings, get_settings
from app.errors import NotAuthorized, NotFound
from app.middleware import RequestIdMiddleware
from app.routers import (
    diagram,
    downloads,
    estimates,
    intake,
    jobs,
    me,
    projects,
    sandbox,
    templates,
    validation,
    versions,
)
from app.routers.admin import admin_router, operator_router

# Public router: no auth. Only /api/health (and, later, the auth callback).
public_router = APIRouter(prefix="/api")


@public_router.get("/health")
def health() -> dict[str, str]:
    """Liveness probe. No auth."""
    return {"status": "ok"}


async def _not_found(_request: Request, _exc: Exception) -> JSONResponse:
    # Same body for "missing" and "belongs to another partner": existence is not disclosed.
    return JSONResponse(status_code=404, content={"detail": "Not found"})


async def _forbidden(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Forbidden"})


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # The outbox publisher and result consumer run only where both queues are configured.
        runner = None
        if settings.background_enabled:
            from app.background import BackgroundRunner
            from app.deps import get_database

            runner = BackgroundRunner(settings, get_database())
            runner.start()
        try:
            yield
        finally:
            if runner is not None:
                runner.stop()

    app = FastAPI(title="Lusiform API", lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(NotFound, _not_found)
    app.add_exception_handler(NotAuthorized, _forbidden)
    app.include_router(public_router)
    app.include_router(me.router)
    app.include_router(projects.router)
    app.include_router(intake.router)
    app.include_router(versions.router)
    app.include_router(jobs.router)
    app.include_router(estimates.router)
    app.include_router(validation.router)
    app.include_router(downloads.router)
    app.include_router(diagram.router)
    app.include_router(templates.router)
    app.include_router(sandbox.admin)
    app.include_router(sandbox.version_router)
    app.include_router(sandbox.plans_router)
    app.include_router(admin_router)
    app.include_router(operator_router)
    return app


app = create_app()
