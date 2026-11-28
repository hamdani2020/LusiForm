"""Idempotent writes: replay the stored response for a repeated `Idempotency-Key`.

Usage in a write route (POST, PUT, PATCH, DELETE under `/api`)::

    return run_idempotent(request, ctx, db, idempotency_key, body, status_code=201, execute=work)

where `work(repos)` does the write through the repository layer and returns the response
model. Behaviour (Requirements 4.4, 8.3):

- No header: `work` runs and its response is returned; nothing is stored.
- First use of a key: `work` runs and the response is stored in the same transaction as
  the write, so a stored key always means the write happened, and a failed write stores
  nothing (a retry re-executes).
- Same key, same request: the stored status and body are returned and `work` does not run.
- Same key, different request: 422.
- Two concurrent first uses: the unique constraint admits one. The loser's transaction
  (write included) rolls back and it replays the winner's response.

Keys are scoped by partner (from the request context) and route (method and path template).
The request hash covers method, route template, path parameters and the validated body.
Request bodies (intake notes are free text) are hashed, never logged, and never put in an
error message.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from app.context import RequestContext
from app.data.database import Database, TenantRepositories

REPLAY_HEADER = "Idempotent-Replayed"
MAX_KEY_LENGTH = 255


def _route_of(request: Request) -> str:
    route = request.scope.get("route")
    template = getattr(route, "path", None) or request.url.path
    return f"{request.method} {template}"


def request_hash(request: Request, body: BaseModel | None) -> str:
    """SHA-256 over the method, route template, path parameters and validated body."""
    payload = {
        "route": _route_of(request),
        "path": {k: str(v) for k, v in request.path_params.items()},
        "body": None if body is None else body.model_dump(mode="json"),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _mismatch() -> HTTPException:
    return HTTPException(
        status_code=422, detail="Idempotency-Key was already used with a different request"
    )


def _replay(status: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=status, content=body, headers={REPLAY_HEADER: "true"})


def _lookup(
    db: Database, ctx: RequestContext, key: str, route: str, digest: str
) -> JSONResponse | None:
    with db.tenant(ctx) as repos:
        found = repos.idempotency_keys.find(key, route)
        if found is None:
            return None
        if found.request_hash != digest:
            raise _mismatch()
        return _replay(found.response_status, found.response_json)


def run_idempotent(
    request: Request,
    ctx: RequestContext,
    db: Database,
    key: str | None,
    body: BaseModel | None,
    *,
    status_code: int,
    execute: Callable[[TenantRepositories], BaseModel],
) -> JSONResponse:
    """Run `execute` once per (partner, route, key); see the module docstring."""
    if key is None:
        with db.tenant(ctx) as repos:
            result = execute(repos)
        return JSONResponse(status_code=status_code, content=result.model_dump(mode="json"))

    if not key.strip() or len(key) > MAX_KEY_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"Idempotency-Key must be 1 to {MAX_KEY_LENGTH} characters"
        )

    route = _route_of(request)
    digest = request_hash(request, body)

    replay = _lookup(db, ctx, key, route, digest)
    if replay is not None:
        return replay

    try:
        with db.tenant(ctx) as repos:
            result = execute(repos)
            content = result.model_dump(mode="json")
            repos.idempotency_keys.store(key, route, digest, status_code, content)
    except IntegrityError:
        # Lost the race on the unique key: our write rolled back with it. Replay the winner.
        replay = _lookup(db, ctx, key, route, digest)
        if replay is None:
            raise
        return replay
    return JSONResponse(status_code=status_code, content=content)
