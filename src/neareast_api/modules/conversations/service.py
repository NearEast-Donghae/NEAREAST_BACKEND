from fastapi import HTTPException
from sqlalchemy import select

from neareast_api.core.repository import record, requireOwner
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Conversation, Message, Source
from neareast_api.modules.agent.ports import AgentUnavailable
from neareast_api.modules.catalog.service import requirePhoto
from neareast_api.modules.preferences.service import getPreferences

MAX_HISTORY_MESSAGES = 20
MAX_HISTORY_CHARACTERS = 24000


def createMessage(session, user, conversationId, payload):
    conversation = requireOwner(session, Conversation, conversationId, user.id)
    existing = session.scalar(
        select(Message).where(
            Message.conversationId == conversationId,
            Message.clientRequestId == payload.clientRequestId,
        )
    )
    attachments = [{"photoId": photoId} for photoId in dict.fromkeys(payload.photoIds)]
    if existing:
        if (
            existing.role != "user"
            or existing.content != payload.content
            or existing.attachments != attachments
        ):
            raise HTTPException(409, "clientRequestId was already used for different content")
        return record(existing)
    for photoId in payload.photoIds:
        requirePhoto(session, photoId, user)
    message = Message(
        conversationId=conversationId,
        role="user",
        content=payload.content,
        attachments=attachments,
        clientRequestId=payload.clientRequestId,
    )
    session.add(message)
    conversation.updatedAt = utcNow()
    session.flush()
    return record(message)


def conversationWindow(session, conversationId, throughMessage):
    messages = session.scalars(
        select(Message)
        .where(
            Message.conversationId == conversationId,
            Message.createdAt <= throughMessage.createdAt,
        )
        .order_by(Message.createdAt.desc(), Message.id.desc())
        .limit(MAX_HISTORY_MESSAGES)
    ).all()
    selected, characterCount = [], 0
    for message in messages:
        if characterCount + len(message.content) > MAX_HISTORY_CHARACTERS:
            break
        selected.append(
            {"role": message.role, "content": message.content, "attachments": message.attachments}
        )
        characterCount += len(message.content)
    return list(reversed(selected))


def createResponse(session, user, conversationId, messageId, agent):
    conversation = requireOwner(session, Conversation, conversationId, user.id)
    target = session.scalar(
        select(Message).where(
            Message.id == messageId,
            Message.conversationId == conversationId,
            Message.role == "user",
        )
    )
    if target is None:
        raise HTTPException(404, "User message not found")
    responseKey = "response:" + messageId
    existing = session.scalar(
        select(Message).where(
            Message.conversationId == conversationId, Message.clientRequestId == responseKey
        )
    )
    if existing:
        return record(existing)
    try:
        result = agent.respond(
            messages=conversationWindow(session, conversationId, target),
            conditions=conversation.travelConditions,
            preferences=getPreferences(session, user.id),
        )
    except AgentUnavailable:
        raise HTTPException(
            503,
            {
                "code": "agent_not_configured",
                "message": "Agent adapter must be configured; no demo answer is substituted",
            },
        ) from None
    sources = session.scalars(
        select(Source).where(Source.id.in_(result.sourceIds), Source.url.is_not(None))
    ).all()
    citations = [
        {"sourceId": source.id, "title": source.title, "url": source.url}
        for source in sources
        if source.url
    ]
    response = Message(
        conversationId=conversationId,
        role="assistant",
        content=result.content,
        clientRequestId=responseKey,
        citations=citations,
    )
    session.add(response)
    conversation.updatedAt = utcNow()
    session.flush()
    return record(response)
