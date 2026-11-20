from collections import defaultdict

from sqlalchemy import delete, select

from neareast_api.core.repository import record
from neareast_api.db.base import utcNow
from neareast_api.db.entities import OnboardingSelection, PhotoTag, Tag, UserPreference
from neareast_api.modules.catalog.service import requirePhoto, validateReferences


def getPreferences(session, userId):
    return [
        record(preference, {"userId"})
        for preference in session.scalars(
            select(UserPreference)
            .where(UserPreference.userId == userId)
            .order_by(UserPreference.tagId, UserPreference.origin),
        )
    ]


def updateOnboarding(session, user, photoIds):
    selectedIds = set(photoIds)
    for photoId in selectedIds:
        requirePhoto(session, photoId, user)
    session.execute(delete(OnboardingSelection).where(OnboardingSelection.userId == user.id))
    session.execute(
        delete(UserPreference).where(
            UserPreference.userId == user.id, UserPreference.origin == "onboarding"
        )
    )
    weights = defaultdict(float)
    for relation in session.scalars(select(PhotoTag).where(PhotoTag.photoId.in_(selectedIds))):
        weights[relation.tagId] += relation.confidence / len(selectedIds)
    for photoId in selectedIds:
        session.add(OnboardingSelection(userId=user.id, photoId=photoId))
    for tagId, weight in weights.items():
        session.add(
            UserPreference(userId=user.id, tagId=tagId, origin="onboarding", weight=min(1, weight))
        )
    user.onboardingCompletedAt = utcNow()
    session.flush()
    return {"photoIds": sorted(selectedIds), "preferences": getPreferences(session, user.id)}


def updateExplicitPreferences(session, user, preferences):
    validateReferences(session, Tag, [preference.tagId for preference in preferences])
    session.execute(
        delete(UserPreference).where(
            UserPreference.userId == user.id, UserPreference.origin == "explicit"
        )
    )
    uniquePreferences = {preference.tagId: preference.weight for preference in preferences}
    for tagId, weight in uniquePreferences.items():
        session.add(UserPreference(userId=user.id, tagId=tagId, origin="explicit", weight=weight))
    session.flush()
    return {"items": getPreferences(session, user.id)}
