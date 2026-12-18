from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger
from os import getenv
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.api.v1 import router
from backend.app.core.config import Settings
from backend.app.core.database import make_engine

logger = getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        app.state.sessions = sessionmaker(engine)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="AgentWatch",
        version="1.0.0",
        description="Tenant policies, vendor onboarding, invoice validation, and governed simulated payments.",
        lifespan=lifespan,
    )
    app.state.settings = settings

    @app.middleware("http")
    async def add_trace_id(request: Request, call_next):
        request.state.trace_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Trace-ID"] = request.state.trace_id
        if request.headers.get("Authorization"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # An unrecognized field name is request content too.
        detail = [{
            "loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"],
            "msg": "Invalid request field", "type": error["type"],
        } for error in exc.errors()]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("Database operation failed (%s, trace %s)",
                     type(exc).__name__, request.state.trace_id)
        return JSONResponse({"detail": "Database operation failed"}, status_code=503)

    app.include_router(router)
    if directory := getenv("AGENTWATCH_CONSOLE_DIR"):
        root = Path(directory)
        if not (root / "index.html").is_file():
            raise RuntimeError("Build the AgentWatch console before starting the API")
        app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

        @app.get("/{route:path}", include_in_schema=False)
        async def console(route: str):
            if route.split("/", 1)[0] == "api":
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            return FileResponse(root / "index.html", headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            })

    return app
