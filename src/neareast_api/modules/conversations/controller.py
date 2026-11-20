from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from neareast_api.api.dto import (
    ConversationDetailResponse,
    ConversationResponse,
    MessageResponse,
    Page,
)
from neareast_api.core.dependencies import DatabaseSession, currentUser
from neareast_api.core.repository import record, requireOwner
from neareast_api.db.entities import Conversation, Message, User
from neareast_api.modules.agent.service import resumeState
from neareast_api.modules.conversations import service
from neareast_api.modules.conversations.dto import ConversationInput, MessageInput, ResponseInput
from neareast_api.modules.plans.service import validateConditions

router = APIRouter(prefix="/conversations", tags=["Conversations"])


@router.get("", response_model=Page[ConversationResponse])
def listConversations(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    conversations = session.scalars(
        select(Conversation)
        .where(Conversation.userId == user.id)
        .order_by(Conversation.updatedAt.desc(), Conversation.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [record(conversation) for conversation in conversations],
        "offset": offset,
        "limit": limit,
    }


@router.post("", status_code=201, response_model=ConversationResponse)
def createConversation(
    payload: ConversationInput,
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    validateConditions(session, user, payload.travelConditions)
    conversation = Conversation(
        userId=user.id,
        title=payload.title,
        travelConditions=payload.travelConditions.model_dump(mode="json"),
    )
    session.add(conversation)
    session.flush()
    return record(conversation)


@router.get("/{conversationId}", response_model=ConversationDetailResponse)
def getConversation(
    conversationId: str, user: User = Depends(currentUser), session: Session = DatabaseSession
):
    conversation = requireOwner(session, Conversation, conversationId, user.id)
    return {**record(conversation), **resumeState(session, conversation)}


@router.put("/{conversationId}", response_model=ConversationResponse)
def replaceConversation(
    conversationId: str,
    payload: ConversationInput,
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    conversation = requireOwner(session, Conversation, conversationId, user.id)
    validateConditions(session, user, payload.travelConditions)
    conversation.title = payload.title
    conversation.travelConditions = payload.travelConditions.model_dump(mode="json")
    session.flush()
    return record(conversation)


@router.delete("/{conversationId}", status_code=204)
def deleteConversation(
    conversationId: str, user: User = Depends(currentUser), session: Session = DatabaseSession
):
    session.delete(requireOwner(session, Conversation, conversationId, user.id))
    return Response(status_code=204)


@router.get("/{conversationId}/messages", response_model=Page[MessageResponse])
def listMessages(
    conversationId: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    requireOwner(session, Conversation, conversationId, user.id)
    messages = session.scalars(
        select(Message)
        .where(Message.conversationId == conversationId)
        .order_by(Message.createdAt, Message.id)
        .offset(offset)
        .limit(limit)
    )
    return {"items": [record(message) for message in messages], "offset": offset, "limit": limit}


@router.post("/{conversationId}/messages", status_code=201, response_model=MessageResponse)
def createMessage(
    conversationId: str,
    payload: MessageInput,
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    return service.createMessage(session, user, conversationId, payload)


@router.post("/{conversationId}/responses", status_code=201, response_model=MessageResponse)
def createResponse(
    conversationId: str,
    payload: ResponseInput,
    request: Request,
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    return service.createResponse(
        session, user, conversationId, payload.messageId, request.app.state.travelAgent
    )
