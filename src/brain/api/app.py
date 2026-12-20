"""FastAPI application factory with liveness and readiness endpoints."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from brain.config import Settings
from brain.core.health import Check, default_checks, run_checks
from brain.core.log import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

_log = logging.getLogger("brain.api")


def _request_id_from(header_value: str | None) -> str:
    """Keep a safe caller value (at most 64 of ``[A-Za-z0-9-]``), otherwise generate one."""
    if header_value is not None and _REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return str(uuid.uuid4())


def create_app(settings: Settings, checks: Mapping[str, Check] | None = None) -> FastAPI:
    """Build the app. ``checks`` default to ``default_checks(settings)``."""
    readiness: Mapping[str, Check] = default_checks(settings) if checks is None else checks
    app = FastAPI(title="The Brain", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _request_id_from(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                # Never return or log exception text; the type is enough for an operator.
                _log.error(
                    "unhandled error",
                    extra={"fields": {"path": request.url.path, "error": type(exc).__name__}},
                )
                response = JSONResponse({"status": "error"}, status_code=500)
            response.headers[REQUEST_ID_HEADER] = request_id
            _log.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "status": response.status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    }
                },
            )
            return response
        finally:
            request_id_var.reset(token)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        results = await run_checks(readiness)
        ready = all(results.values())
        body = {
            "status": "ok" if ready else "failed",
            "checks": {name: "ok" if passed else "failed" for name, passed in results.items()},
        }
        return JSONResponse(body, status_code=200 if ready else 503)

    return app
