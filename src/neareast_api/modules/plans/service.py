from fastapi import HTTPException
from sqlalchemy import delete, select

from neareast_api.core.repository import record, requireOwner
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.entities import Conversation, Place, PlanLeg, PlanStop, Tag, TravelPlan
from neareast_api.modules.catalog.service import requirePhoto, validateReferences


def validateConditions(session, user, conditions):
    placeIds = conditions.requiredPlaceIds + [
        identifier for identifier in (conditions.startPlaceId, conditions.endPlaceId) if identifier
    ]
    validateReferences(session, Place, placeIds)
    validateReferences(session, Tag, conditions.preferredTagIds + conditions.excludedTagIds)
    for photoId in conditions.selectedPhotoIds:
        requirePhoto(session, photoId, user)


def planResponse(session, plan):
    proposal = session.scalar(
        select(AiJob).where(AiJob.confirmedPlanId == plan.id).order_by(AiJob.createdAt.desc())
    )
    matchingProposal = (
        proposal is not None and proposal.result.get("confirmedRevision") == plan.revision
    )
    return dict(
        record(plan),
        aiProposal=proposal.result if matchingProposal else None,
        stops=[
            record(stop)
            for stop in session.scalars(
                select(PlanStop).where(PlanStop.planId == plan.id).order_by(PlanStop.position)
            )
        ],
        legs=[
            record(leg)
            for leg in session.scalars(
                select(PlanLeg).where(PlanLeg.planId == plan.id).order_by(PlanLeg.position)
            )
        ],
    )


def savePlan(session, user, payload, planId=None):
    validateConditions(session, user, payload.conditions)
    if payload.conversationId:
        requireOwner(session, Conversation, payload.conversationId, user.id)
    validateReferences(session, Place, [stop.placeId for stop in payload.stops])
    for stop in payload.stops:
        if stop.photoId:
            requirePhoto(session, stop.photoId, user)
    if planId:
        plan = session.scalar(
            select(TravelPlan)
            .where(TravelPlan.id == planId, TravelPlan.userId == user.id)
            .with_for_update()
        )
        if plan is None:
            raise HTTPException(404, "Plan not found")
        if plan.revision != payload.expectedRevision:
            raise HTTPException(409, "Plan changed; reload before replacing it")
        plan.revision += 1
        session.execute(delete(PlanStop).where(PlanStop.planId == plan.id))
        session.execute(delete(PlanLeg).where(PlanLeg.planId == plan.id))
    else:
        plan = TravelPlan(userId=user.id)
        session.add(plan)
    plan.title = payload.title
    plan.conversationId = payload.conversationId
    plan.transportMode = payload.conditions.transportMode
    plan.startsAt = payload.conditions.startsAt
    plan.endsAt = payload.conditions.endsAt
    plan.conditions = payload.conditions.model_dump(mode="json")
    # User-saved times are not evidence that transit, parking or access has been checked.
    plan.verificationStatus = "unverified"
    plan.explanation = None
    session.flush()
    for position, stop in enumerate(payload.stops):
        place = session.get(Place, stop.placeId)
        session.add(
            PlanStop(
                planId=plan.id,
                position=position,
                **stop.model_dump(),
                placeSnapshot={
                    "name": place.name,
                    "latitude": place.latitude,
                    "longitude": place.longitude,
                    "coordinateStatus": place.coordinateStatus,
                    "address": place.address,
                },
            )
        )
    session.flush()
    return planResponse(session, plan)
