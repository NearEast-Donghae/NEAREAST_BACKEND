from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from neareast_api.core.dependencies import currentUser, getSession
from neareast_api.core.repository import record, requireOwner
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.entities import TravelPlan, User
from neareast_api.modules.planning.dto import (
    Confirmation,
    ProposalRequest,
    RevisionRequest,
    RoutePreviewRequest,
)
from neareast_api.modules.planning.lighting import lightWindows
from neareast_api.modules.planning.preview import previewRoute
from neareast_api.modules.planning.service import confirmProposal, createProposal

router = APIRouter(tags=["AI photography plans"])


@router.post("/routes")
def previewTripRoute(
    payload: RoutePreviewRequest,
    request: Request,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    """Legs between places in the given order; distance and time come only from TMAP."""
    return previewRoute(
        session,
        request.app.state.settings,
        payload.placeIds,
        payload.optimize,
        mode=payload.mode,
        departureAt=payload.departureAt,
    )


@router.post("/plan-proposals", status_code=202)
def requestPlan(
    payload: ProposalRequest,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return record(createProposal(session, user, payload))


@router.get("/plan-proposals/{proposalId}")
def getProposal(
    proposalId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    proposal = requireOwner(session, AiJob, proposalId, user.id)
    if proposal.kind != "travel_plan":
        raise HTTPException(404, "Proposal not found")
    return record(proposal)


@router.post("/plan-proposals/{proposalId}/confirmations", status_code=201)
def confirmPlan(
    proposalId: str,
    payload: Confirmation,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return confirmProposal(session, user, proposalId, payload)


@router.post("/plans/{planId}/revision-proposals", status_code=202)
def revisePlan(
    planId: str,
    payload: RevisionRequest,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    plan = requireOwner(session, TravelPlan, planId, user.id)
    if plan.revision != payload.expectedRevision:
        raise HTTPException(409, "Plan changed; reload before requesting a revision")
    return record(createProposal(session, user, payload, basePlan=plan))


@router.get("/light-windows")
def getLightWindows(
    travelDate: date,
    latitude: float = Query(ge=37.3, le=37.7),
    longitude: float = Query(ge=128.8, le=129.3),
):
    return lightWindows(latitude, longitude, travelDate)
