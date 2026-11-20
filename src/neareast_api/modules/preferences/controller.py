from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from neareast_api.api.dto import RecommendationResponse
from neareast_api.core.dependencies import currentUser, getSession
from neareast_api.db.entities import OnboardingSelection, Photo, PhotoTag, User, UserPreference
from neareast_api.modules.catalog.dto import OnboardingRequest, PreferenceRequest
from neareast_api.modules.catalog.service import photoResponses
from neareast_api.modules.preferences import service

router = APIRouter(tags=["Preferences"])


@router.get("/users/me/onboarding")
def getOnboarding(user: User = Depends(currentUser), session: Session = Depends(getSession)):
    return {
        "completedAt": user.onboardingCompletedAt,
        "photoIds": list(
            session.scalars(
                select(OnboardingSelection.photoId).where(OnboardingSelection.userId == user.id),
            )
        ),
    }


@router.put("/users/me/onboarding")
def putOnboarding(
    payload: OnboardingRequest,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return service.updateOnboarding(session, user, payload.photoIds)


@router.get("/users/me/preferences")
def getPreferences(user: User = Depends(currentUser), session: Session = Depends(getSession)):
    return {"items": service.getPreferences(session, user.id)}


@router.put("/users/me/preferences")
def putPreferences(
    payload: PreferenceRequest,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return service.updateExplicitPreferences(session, user, payload.preferences)


@router.get("/users/me/photo-recommendations", response_model=RecommendationResponse)
def recommendPhotos(
    tagId: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    explicitWeight = func.max(
        case((UserPreference.origin == "explicit", UserPreference.weight), else_=None)
    )
    onboardingWeight = func.max(
        case((UserPreference.origin == "onboarding", UserPreference.weight), else_=None)
    )
    effectiveWeights = (
        select(
            UserPreference.tagId,
            func.coalesce(explicitWeight, onboardingWeight, 0).label("weight"),
        )
        .where(UserPreference.userId == user.id)
        .group_by(UserPreference.tagId)
        .subquery()
    )
    scores = (
        select(
            PhotoTag.photoId,
            func.sum(PhotoTag.confidence * effectiveWeights.c.weight).label("score"),
        )
        .join(
            effectiveWeights,
            effectiveWeights.c.tagId == PhotoTag.tagId,
        )
        .group_by(PhotoTag.photoId)
        .subquery()
    )
    query = (
        select(Photo, func.coalesce(scores.c.score, 0))
        .outerjoin(scores, scores.c.photoId == Photo.id)
        .where(Photo.publicationStatus == "published")
    )
    if tagId:
        # A current request filters first; stored tastes only rank within that request.
        query = query.where(Photo.id.in_(select(PhotoTag.photoId).where(PhotoTag.tagId == tagId)))
    rows = session.execute(
        query.order_by(func.coalesce(scores.c.score, 0).desc(), Photo.id)
        .offset(offset)
        .limit(limit)
    ).all()
    items = photoResponses(session, [row[0] for row in rows], user)
    for item, row in zip(items, rows, strict=True):
        item["recommendationScore"] = float(row[1])
    return {
        "items": items,
        "offset": offset,
        "limit": limit,
        "basis": "explicitRequestThenStoredPreferences",
    }
