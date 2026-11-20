from functools import lru_cache

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

router = APIRouter(tags=["Health"])


@lru_cache(maxsize=1)
def requiredRevisions():
    return set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())


@router.get("/health/live")
def liveness():
    return {"status": "ok"}


@router.get("/health/ready")
def readiness(request: Request):
    try:
        with request.app.state.databaseEngine.connect() as connection:
            revisions = set(
                connection.execute(text("SELECT version_num FROM alembic_version")).scalars()
            )
            if revisions != requiredRevisions():
                return JSONResponse(status_code=503, content={"status": "schema_not_ready"})
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "database_unavailable"})
    return {"status": "ready"}
