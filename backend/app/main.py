"""FastAPI app: middleware (request id, security headers, Origin/CSRF check, body cap), routers."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routers import admin, auth, interview, jobs, me, misc, resume

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("vfj")

SAFE = {"GET", "HEAD", "OPTIONS"}
CSRF_EXEMPT = ("/api/webhooks/",)  # signed by Stripe instead
MAX_BODY = 7 * 1024 * 1024
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(self)",
    "Cache-Control": "no-store",
}


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="VFJ API",
        version="0.1.0",
        docs_url="/api/docs" if not s.is_prod else None,  # no public schema in prod
        openapi_url="/api/openapi.json" if not s.is_prod else None,
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-vercel-id", uuid.uuid4().hex[:12])
        t0 = time.perf_counter()
        if request.method not in SAFE and not request.url.path.startswith(CSRF_EXEMPT):
            origin = request.headers.get("origin") or ""
            # Browsers always send Origin on cross-site POSTs; require it to be ours.
            if origin and origin.rstrip("/") not in s.allowed_origins and not _same_host(origin, request):
                return JSONResponse({"detail": "Cross-site request blocked."}, 403)
            if not origin and request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Cross-site request blocked."}, 403)
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > MAX_BODY:
                return JSONResponse({"detail": "Request too large."}, 413)
        resp = await call_next(request)
        for k, val in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, val)
        if not s.is_dev:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        resp.headers["X-Request-Id"] = rid
        log.info("%s %s %s %dms rid=%s", request.method, request.url.path, resp.status_code,
                 (time.perf_counter() - t0) * 1000, rid)
        return resp

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        errs = [{"field": ".".join(str(x) for x in e["loc"][1:]), "msg": e["msg"]} for e in exc.errors()][:10]
        return JSONResponse({"detail": "Invalid request.", "errors": errs}, 422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        if isinstance(exc, HTTPException):
            raise exc
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": "Something went wrong. Please try again."}, 500)

    for r in (auth.router, me.router, resume.router, jobs.router, interview.router, misc.router, admin.router):
        app.include_router(r)

    if s.is_dev:  # local dev: serve the front end (web/) on the same origin as /api, like Vercel does
        from pathlib import Path

        from fastapi.staticfiles import StaticFiles

        web = Path(__file__).resolve().parents[2] / "web"
        if web.is_dir():
            app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


def _same_host(origin: str, request: Request) -> bool:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return origin.split("://", 1)[-1].rstrip("/") == host


app = create_app()
