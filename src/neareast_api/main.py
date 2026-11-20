from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from neareast_api.api.health import router as healthRouter
from neareast_api.api.router import buildApiRouter
from neareast_api.core.body_limit import BodyLimitMiddleware
from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.storage import MediaStorage
from neareast_api.modules.agent.ports import UnconfiguredAgent


@asynccontextmanager
async def lifespan(app):
    yield
    app.state.databaseEngine.dispose()


def createApp(settings=None, databaseEngine=None, travelAgent=None):
    settings = settings or Settings.fromEnv()
    app = FastAPI(
        title="NEAREAST Photography API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if settings.docsEnabled else None,
        openapi_url="/openapi.json" if settings.docsEnabled else None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.databaseEngine = (
        databaseEngine if databaseEngine is not None else createDatabaseEngine(settings)
    )
    app.state.sessionFactory = sessionmaker(app.state.databaseEngine, expire_on_commit=False)
    app.state.mediaStorage = MediaStorage(settings)
    app.state.travelAgent = travelAgent or UnconfiguredAgent()
    app.add_middleware(BodyLimitMiddleware, maxBytes=settings.maxUploadBytes + 1048576)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            origin.strip() for origin in settings.corsOrigins.split(",") if origin.strip()
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(RequestValidationError)
    async def validationError(request, exception):
        # Pydantic includes submitted passwords in default error payloads.
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
                    for error in exception.errors()
                ]
            },
        )

    @app.exception_handler(IntegrityError)
    async def integrityError(request, exception):
        return JSONResponse(status_code=409, content={"detail": "Resource conflict"})

    @app.exception_handler(SQLAlchemyError)
    async def databaseError(request, exception):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable"})

    @app.middleware("http")
    async def responseHeaders(request: Request, callNext):
        if request.method in {"POST", "PUT", "PATCH"}:
            length = request.headers.get("content-length")
            if length and (not length.isdigit() or int(length) > settings.maxUploadBytes + 1048576):
                return JSONResponse(status_code=413, content={"detail": "Request body too large"})
        response = await callNext(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/v1/capabilities", tags=["Health"])
    def capabilities():
        return {
            "agentConfigured": not isinstance(app.state.travelAgent, UnconfiguredAgent),
            # Neary chat turns (POST /conversations/{id}/turns) need the same key as planning.
            "nearyConfigured": bool(settings.openaiApiKey.get_secret_value()),
            "photoAnalysisConfigured": bool(settings.openaiApiKey.get_secret_value()),
            "planningConfigured": bool(settings.openaiApiKey.get_secret_value()),
            "routeProviderConfigured": bool(settings.tmapApiKey.get_secret_value()),
            "transitProviderConfigured": bool(settings.tmapTransitApiKey.get_secret_value()),
            "liveEventIngestionConfigured": False,
            "mediaBackend": settings.mediaBackend,
        }

    app.include_router(healthRouter)
    app.include_router(buildApiRouter())
    return app
