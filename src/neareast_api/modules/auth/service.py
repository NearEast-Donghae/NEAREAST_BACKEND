import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from neareast_api.core.security import DUMMY_HASH, hashToken, passwordHasher, verifyPassword
from neareast_api.db.base import utcNow
from neareast_api.db.entities import AuthSession, Photo, User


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


def deleteUser(session, user):
    # photos.ownerId is SET NULL on user delete, and an ownerless photo is a catalog photo:
    # uploads must go first or a withdrawn member's pictures would turn into public catalog items.
    storageKeys = [
        key
        for key in session.scalars(select(Photo.storageKey).where(Photo.ownerId == user.id))
        if key
    ]
    session.execute(delete(Photo).where(Photo.ownerId == user.id))
    # Sessions, likes, saves, preferences, conversations and plans cascade from users.id.
    session.execute(delete(User).where(User.id == user.id))
    session.expunge(user)
    return storageKeys
