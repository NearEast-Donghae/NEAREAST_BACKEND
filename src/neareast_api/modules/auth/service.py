import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from neareast_api.core.security import DUMMY_HASH, hashToken, passwordHasher, verifyPassword
from neareast_api.db.base import utcNow
from neareast_api.db.entities import AuthSession, User


def createUser(session, request):
    user = User(
        email=request.email,
        nickname=request.nickname,
        passwordHash=passwordHasher.hash(request.password),
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "Email already registered") from None
    return user


def createSession(session, request, settings):
    user = session.scalar(select(User).where(User.email == request.email))
    validPassword = verifyPassword(user.passwordHash if user else DUMMY_HASH, request.password)
    if user is None or not validPassword:
        raise HTTPException(401, "Invalid email or password")
    token = secrets.token_urlsafe(48)
    expiresAt = utcNow() + timedelta(hours=settings.sessionHours)
    session.add(AuthSession(tokenHash=hashToken(token), userId=user.id, expiresAt=expiresAt))
    session.flush()
    return {"accessToken": token, "tokenType": "bearer", "expiresAt": expiresAt}
