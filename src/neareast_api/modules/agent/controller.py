from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session

from neareast_api.core.dependencies import currentUser, getSession
from neareast_api.db.entities import User
from neareast_api.modules.agent import service
from neareast_api.modules.agent.dto import TurnRequest

router = APIRouter(prefix="/conversations", tags=["Neary"])


@router.post("/{conversationId}/turns", status_code=202)
def createTurn(
    conversationId: str,
    payload: TurnRequest,
    request: Request,
    background: BackgroundTasks,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    """Sends a message to Neary. The answer is produced in the background: poll the turn."""
    turn, created = service.createTurn(
        session, user, conversationId, payload, request.app.state.settings
    )
    response = service.turnResponse(session, turn)
    # The turn must be visible to the background task's own session before it starts.
    session.commit()
    if created:
        background.add_task(
            service.runTurn,
            request.app,
            turn.id,
            getattr(request.app.state, "agentClient", None),
            getattr(request.app.state, "agentRouteProvider", None),
        )
    return response


@router.get("/{conversationId}/turns/{turnId}")
def getTurn(
    conversationId: str,
    turnId: str,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    return service.getTurn(session, user, conversationId, turnId)
