from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from neareast_api.api.dto import Page, PlanResponse, PlanSummary
from neareast_api.core.dependencies import currentUser, getSession
from neareast_api.core.repository import record, requireOwner
from neareast_api.db.entities import TravelPlan, User
from neareast_api.modules.plans import service
from neareast_api.modules.plans.dto import PlanInput, PlanReplacement

router = APIRouter(prefix="/plans", tags=["Travel plans"])


@router.get("", response_model=Page[PlanSummary])
def listPlans(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    plans = session.scalars(
        select(TravelPlan)
        .where(TravelPlan.userId == user.id)
        .order_by(TravelPlan.updatedAt.desc(), TravelPlan.id)
        .offset(offset)
        .limit(limit)
    )
    return {"items": [record(plan) for plan in plans], "offset": offset, "limit": limit}


@router.post("", status_code=201, response_model=PlanResponse)
def createPlan(
    payload: PlanInput, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    return service.savePlan(session, user, payload)


@router.get("/{planId}", response_model=PlanResponse)
def getPlan(planId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)):
    return service.planResponse(session, requireOwner(session, TravelPlan, planId, user.id))


@router.put("/{planId}", response_model=PlanResponse)
def replacePlan(
    planId: str,
    payload: PlanReplacement,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return service.savePlan(session, user, payload, planId)


@router.delete("/{planId}", status_code=204)
def deletePlan(
    planId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    session.delete(requireOwner(session, TravelPlan, planId, user.id))
    return Response(status_code=204)
