import logging

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from neareast_api.api.dto import ProfileResponse, SessionResponse
from neareast_api.core.dependencies import bearer, currentUser, getSession
from neareast_api.core.repository import record
from neareast_api.core.security import hashToken
from neareast_api.db.entities import AuthSession, User
from neareast_api.modules.auth import service
from neareast_api.modules.auth.dto import LoginRequest, ProfileUpdate, SignupRequest, UserResponse

router = APIRouter(tags=["Accounts"])
logger = logging.getLogger(__name__)


@router.post("/users", status_code=201, response_model=UserResponse)
def signup(payload: SignupRequest, session: Session = Depends(getSession)):
    return service.createUser(session, payload)


@router.post("/sessions", status_code=201, response_model=SessionResponse)
def login(payload: LoginRequest, request: Request, session: Session = Depends(getSession)):
    return service.createSession(session, payload, request.app.state.settings)


@router.delete("/sessions/current", status_code=204)
def logout(
    user: User = Depends(currentUser),
    credentials=Depends(bearer),
    session: Session = Depends(getSession),
):
    session.delete(session.get(AuthSession, hashToken(credentials.credentials)))
    return Response(status_code=204)


@router.get("/users/me", response_model=ProfileResponse)
def getProfile(user: User = Depends(currentUser)):
    return record(user, {"passwordHash"})


@router.patch("/users/me", response_model=UserResponse)
def updateProfile(payload: ProfileUpdate, user: User = Depends(currentUser)):
    user.nickname = payload.nickname
    return user


@router.delete("/users/me", status_code=204)
def deleteAccount(
    request: Request, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    userId = user.id
    storageKeys = service.deleteUser(session, user)
    # Files go only after the rows are gone for good; a failed commit must not orphan photos.
    session.commit()
    for storageKey in storageKeys:
        try:
            request.app.state.mediaStorage.deleteImage(storageKey)
        except Exception:
            logger.exception("Image of withdrawn user %s was not removed: %s", userId, storageKey)
    return Response(status_code=204)
