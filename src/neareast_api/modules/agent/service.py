import logging
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from neareast_api.core.llm import OpenAiClient
from neareast_api.core.repository import record, requireOwner
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.base import asUtc, utcNow
from neareast_api.db.entities import Conversation, Message, PlanStop, User
from neareast_api.modules.agent.embeddings import QueryEmbedder
from neareast_api.modules.agent.loop import TURN_BUDGET_SECONDS, runAgent
from neareast_api.modules.agent.search import getIndex, spotsOnTheWay
from neareast_api.modules.agent.tools import MAX_TRIP_PHOTOS, ToolContext, latestPlan, tripSummary
from neareast_api.modules.planning.lighting import KST
from neareast_api.modules.preferences.service import getPreferences

logger = logging.getLogger(__name__)

TURN_KIND = "agent_turn"
# Longer than a turn may run: past this a "running" turn belongs to a process that died.
TURN_LEASE_SECONDS = TURN_BUDGET_SECONDS + 45
HISTORY_MESSAGES = 12
HISTORY_CHARACTERS = 6000
LAST_RESULT_ITEMS = 12
STATE_STOPS = 12
WEEKDAYS = "월화수목금토일"
# The title a conversation is created with until its first message names it.
DEFAULT_TITLE = "새 출사 여행"
TITLE_LENGTH = 40


def titleFrom(content):
    line = " ".join(content.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1] + "…"


def requestKey(user, conversationId, clientRequestId):
    return f"{user.id}:{conversationId}:{clientRequestId}"


def expired(job):
    return job.leaseUntil is None or asUtc(job.leaseUntil) < utcNow()


def enforceRateLimit(session, user, settings):
    now = utcNow()
    for window, limit, code in (
        (timedelta(minutes=1), settings.agentTurnsPerMinute, "agent_rate_limited"),
        (timedelta(days=1), settings.agentTurnsPerDay, "agent_daily_limit_reached"),
    ):
        used = session.scalar(
            select(func.count())
            .select_from(AiJob)
            .where(
                AiJob.userId == user.id,
                AiJob.kind == TURN_KIND,
                AiJob.createdAt >= now - window,
            )
        )
        if used >= limit:
            raise HTTPException(
                429,
                {"code": code, "limit": limit},
                headers={"Retry-After": str(int(window.total_seconds()))},
            )


def visibleTripPhotos(session, photoIds):
    """The client's collected photos that Neary can work with, in the client's order."""
    index = getIndex(session)
    return [photoId for photoId in dict.fromkeys(photoIds) if photoId in index.photos][
        :MAX_TRIP_PHOTOS
    ]


def resumeState(session, conversation):
    """The collected photos and the turn still being answered, for reopening a conversation."""
    state = conversation.agentState or {}
    active = session.get(AiJob, state["activeTurnId"]) if state.get("activeTurnId") else None
    isRunning = active is not None and active.status == "running" and not expired(active)
    return {
        # Photos deleted or hidden since they were collected are left out.
        "tripPhotoIds": visibleTripPhotos(session, state.get("tripPhotoIds") or []),
        # A turn whose process died is not reported: nothing will ever answer it.
        "activeTurnId": active.id if isRunning else None,
    }


def createTurn(session, user, conversationId, payload, settings):
    conversation = requireOwner(session, Conversation, conversationId, user.id)
    key = requestKey(user, conversationId, payload.clientRequestId)
    existing = session.scalar(select(AiJob).where(AiJob.kind == TURN_KIND, AiJob.requestKey == key))
    if existing:
        # A retried request gets the turn it already started, never a second answer.
        if existing.input.get("content") != payload.content:
            raise HTTPException(409, "clientRequestId was already used for different content")
        return existing, False
    state = dict(conversation.agentState or {})
    active = session.get(AiJob, state.get("activeTurnId")) if state.get("activeTurnId") else None
    if active and active.status == "running" and not expired(active):
        raise HTTPException(409, {"code": "turn_in_progress", "turnId": active.id})
    enforceRateLimit(session, user, settings)
    isFirstMessage = (
        session.scalar(select(Message.id).where(Message.conversationId == conversationId).limit(1))
        is None
    )
    if isFirstMessage and conversation.title == DEFAULT_TITLE:
        # The list of earlier conversations shows what each one was about.
        conversation.title = titleFrom(payload.content)
    message = Message(
        conversationId=conversationId,
        role="user",
        content=payload.content,
        clientRequestId=payload.clientRequestId,
    )
    session.add(message)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "clientRequestId was already used in this conversation") from None
    turn = AiJob(
        userId=user.id,
        kind=TURN_KIND,
        requestKey=key,
        status="running",
        attempts=1,
        leaseUntil=utcNow() + timedelta(seconds=TURN_LEASE_SECONDS),
        input={
            "conversationId": conversationId,
            "messageId": message.id,
            "content": payload.content,
        },
    )
    session.add(turn)
    session.flush()
    if payload.tripPhotoIds is not None:
        state["tripPhotoIds"] = visibleTripPhotos(session, payload.tripPhotoIds)
    state["activeTurnId"] = turn.id
    conversation.agentState = state
    conversation.updatedAt = utcNow()
    session.flush()
    return turn, True


def history(session, conversationId, throughMessage):
    """Earlier messages of the conversation, oldest first, within a size the model can read."""
    messages = session.scalars(
        select(Message)
        .where(
            Message.conversationId == conversationId,
            Message.role.in_(["user", "assistant"]),
            Message.createdAt <= throughMessage.createdAt,
            Message.id != throughMessage.id,
        )
        .order_by(Message.createdAt.desc(), Message.id.desc())
        .limit(HISTORY_MESSAGES)
    ).all()
    selected, characters = [], 0
    for message in messages:
        characters += len(message.content)
        if characters > HISTORY_CHARACTERS:
            break
        selected.append(message)
    return list(reversed(selected))


def lastResults(messages):
    """What the user saw last, so "두 번째 사진" can be resolved to an id."""
    for message in reversed(messages):
        if message.role != "assistant":
            continue
        results = {}
        for card in message.attachments or []:
            if card.get("type") == "photos":
                results["photos"] = [
                    {"photoId": item["photoId"], "place": item.get("placeName")}
                    for item in card["items"][:LAST_RESULT_ITEMS]
                ]
            elif card.get("type") == "spots":
                results["spots"] = [
                    {"placeId": item["placeId"], "name": item["name"]}
                    for item in card["items"][:LAST_RESULT_ITEMS]
                ]
            elif card.get("type") == "place":
                results["place"] = {"placeId": card["placeId"], "name": card["name"]}
        return results
    return {}


def hourMinute(value):
    if not value:
        return None
    moment = datetime.fromisoformat(value) if isinstance(value, str) else asUtc(value)
    return moment.astimezone(KST).strftime("%m-%d %H:%M")


def proposalState(session, user, jobId, index=None):
    job = session.get(AiJob, jobId) if jobId else None
    if job is None or job.userId != user.id or job.kind != "travel_plan":
        return None
    summary = {"jobId": job.id, "status": job.status}
    if job.status == "failed":
        summary["errorCode"] = job.errorCode
    if job.status == "completed":
        result = job.result or {}
        summary["confirmed"] = bool(job.confirmedPlanId)
        if result.get("needsInput"):
            summary["needsInput"] = result["needsInput"]
        else:
            summary["feasible"] = bool(result.get("feasible"))
            summary["title"] = result.get("title")
            days = result.get("days", [])
            summary["stops"] = [
                {
                    "name": stop["name"],
                    "arrival": hourMinute(stop["arrivalAt"]),
                    "departure": hourMinute(stop["departureAt"]),
                }
                for day in days
                for stop in day.get("stops", [])
            ][:STATE_STOPS]
            # Hours kept free for a meal; the restaurant is the traveller's choice, with the ones
            # a short walk away named when the catalog knows any.
            summary["meals"] = [
                {
                    "label": item["label"],
                    "from": hourMinute(item["startsAt"]),
                    **(
                        {"nearbyRestaurants": [near["name"] for near in item["suggestions"]]}
                        if item.get("suggestions")
                        else {}
                    ),
                }
                for day in days
                for item in day.get("breaks", [])
            ]
            if result.get("leftOutPlaces"):
                # Collected places the plan could not fit: Neary says so instead of hiding it.
                summary["leftOut"] = result["leftOutPlaces"]
            if any(day.get("mealBreaksOmitted") for day in days):
                summary["mealBreaksOmitted"] = True
            if index is not None:
                summary["onTheWay"] = [
                    {"name": item["name"], "between": item["between"]}
                    for item in spotsOnTheWay(
                        index, [stop["placeId"] for day in days for stop in day.get("stops", [])]
                    )
                ]
    return summary


def planState(session, context):
    plan = latestPlan(context)
    if plan is None:
        return None
    stops = session.scalars(
        select(PlanStop).where(PlanStop.planId == plan.id).order_by(PlanStop.position)
    ).all()
    return {
        "planId": plan.id,
        "title": plan.title,
        "revision": plan.revision,
        "startsAt": hourMinute(plan.startsAt),
        "endsAt": hourMinute(plan.endsAt),
        "transportMode": plan.transportMode,
        "stops": [
            {
                "name": context.index.places[stop.placeId].name
                if stop.placeId in context.index.places
                else stop.placeSnapshot.get("name"),
                "arrival": hourMinute(stop.arrivalAt),
                "required": stop.isRequired,
            }
            for stop in stops
        ][:STATE_STOPS],
    }


def buildState(session, context, earlier):
    now = utcNow().astimezone(KST)
    preferences = sorted(getPreferences(session, context.user.id), key=lambda item: -item["weight"])
    tastes = [
        context.index.tags[item["tagId"]].name
        for item in preferences
        if item["tagId"] in context.index.tags
    ]
    summary = tripSummary(context)
    return {
        "now": now.isoformat(timespec="minutes"),
        "weekday": WEEKDAYS[now.weekday()] + "요일",
        "trip": {
            "photoCount": len(summary["photoIds"]),
            "places": [place["name"] for place in summary["places"]],
        },
        "tastes": list(dict.fromkeys(tastes))[:5],
        "lastResults": lastResults(earlier),
        "proposal": proposalState(
            session, context.user, context.state.get("proposalJobId"), context.index
        ),
        "plan": planState(session, context),
    }


def queryEmbedder(app):
    """One embedder per application, so phrases asked before are not embedded again."""
    embedder = getattr(app.state, "agentEmbedder", None)
    if embedder is None:
        embedder = app.state.agentEmbedder = QueryEmbedder(app.state.settings)
    return embedder


def runTurn(app, turnId, client=None, routeProvider=None):
    """Answers one user message. Runs after the request returned; never raises."""
    settings = app.state.settings
    with app.state.sessionFactory() as session:
        try:
            turn = session.get(AiJob, turnId)
            if turn is None or turn.kind != TURN_KIND or turn.status != "running":
                return
            conversation = session.get(Conversation, turn.input["conversationId"])
            user = session.get(User, turn.userId)
            message = session.get(Message, turn.input["messageId"])
            if conversation is None or user is None or message is None:
                turn.status, turn.errorCode, turn.completedAt = "failed", "turn_orphaned", utcNow()
                session.commit()
                return
            state = dict(conversation.agentState or {})
            context = ToolContext(
                session=session,
                user=user,
                settings=settings,
                conversation=conversation,
                index=getIndex(session),
                turnId=turn.id,
                trip=list(state.get("tripPhotoIds") or []),
                state=state,
                routeProvider=routeProvider,
                embedder=queryEmbedder(app),
            )
            earlier = history(session, conversation.id, message)
            context.message = message.content
            context.userTexts = [item.content for item in earlier if item.role == "user"] + [
                message.content
            ]
            transcript = [{"role": item.role, "content": item.content} for item in earlier]
            transcript.append({"role": "user", "content": message.content})
            outcome = runAgent(
                client or OpenAiClient(settings),
                context,
                buildState(session, context, earlier),
                transcript,
                message.content,
                model=settings.agentModel or None,
            )
            answer = Message(
                conversationId=conversation.id,
                role="assistant",
                content=outcome["reply"],
                attachments=outcome["cards"],
                clientRequestId="turn:" + turn.id,
            )
            session.add(answer)
            session.flush()
            conversation = session.get(Conversation, conversation.id)
            conversation.agentState = {
                **context.state,
                "tripPhotoIds": list(context.trip),
                "activeTurnId": None,
            }
            conversation.updatedAt = utcNow()
            turn.result = {
                "messageId": answer.id,
                "suggestions": outcome["suggestions"],
                "degraded": outcome["degraded"],
                "tripPhotoIds": list(context.trip),
                "trace": outcome["trace"],
            }
            turn.status, turn.errorCode = "completed", outcome["errorCode"]
            turn.completedAt, turn.leaseUntil = utcNow(), None
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("Agent turn %s failed", turnId)
            turn = session.get(AiJob, turnId)
            if turn is not None and turn.status == "running":
                turn.status, turn.errorCode = "failed", "internal_processing_error"
                turn.completedAt, turn.leaseUntil = utcNow(), None
                session.commit()


def turnResponse(session, turn):
    message = session.get(Message, turn.result.get("messageId")) if turn.result else None
    conversation = session.get(Conversation, turn.input["conversationId"])
    state = (conversation.agentState if conversation else None) or {}
    return {
        "turnId": turn.id,
        "conversationId": turn.input["conversationId"],
        "status": turn.status,
        # A completed turn may carry the code of a failure it recovered from.
        "errorCode": turn.errorCode,
        "userMessageId": turn.input["messageId"],
        "message": record(message) if message else None,
        "suggestions": (turn.result or {}).get("suggestions", []),
        "degraded": bool((turn.result or {}).get("degraded")),
        "tripPhotoIds": (turn.result or {}).get("tripPhotoIds", state.get("tripPhotoIds", [])),
        "createdAt": turn.createdAt,
    }


def getTurn(session, user, conversationId, turnId):
    requireOwner(session, Conversation, conversationId, user.id)
    turn = session.get(AiJob, turnId)
    if (
        turn is None
        or turn.userId != user.id
        or turn.kind != TURN_KIND
        or turn.input.get("conversationId") != conversationId
    ):
        raise HTTPException(404, "Turn not found")
    if turn.status == "running" and expired(turn):
        # The process answering it is gone; the client may ask again.
        turn.status, turn.errorCode, turn.completedAt = "failed", "turn_interrupted", utcNow()
        session.flush()
    return turnResponse(session, turn)
