from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from neareast_api.core.security import hashToken
from neareast_api.db.base import utcNow
from neareast_api.db.entities import AuthSession, User

bearer = HTTPBearer(auto_error=False)


def getSession(request: Request):
    with request.app.state.sessionFactory() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def optionalUser(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(getSession),
):
    if credentials is None:
        return None
    user = session.scalar(
        select(User)
        .join(AuthSession)
        .where(
            AuthSession.tokenHash == hashToken(credentials.credentials),
            AuthSession.expiresAt > utcNow(),
        )
    )
    if user is None:
        raise HTTPException(
            401, "Invalid or expired session", headers={"WWW-Authenticate": "Bearer"}
        )
    return user


def currentUser(user: User | None = Depends(optionalUser)):
    if user is None:
        raise HTTPException(401, "Login required", headers={"WWW-Authenticate": "Bearer"})
    return user
