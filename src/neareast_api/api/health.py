from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

router = APIRouter(tags=["Health"])


@router.get("/health/live")
def liveness():
    return {"status": "ok"}


@router.get("/health/ready")
def readiness(request: Request):
    try:
        with request.app.state.databaseEngine.connect() as connection:
            revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            if revision != "0002_ai_planning":
                return JSONResponse(status_code=503, content={"status": "schema_not_ready"})
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "database_unavailable"})
    return {"status": "ready"}
