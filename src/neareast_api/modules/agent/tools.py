import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from neareast_api.core.llm import AiFailure, strictSchema
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Photo, TravelPlan
from neareast_api.modules.agent.gazetteer import parseRadius, parseScope
from neareast_api.modules.agent.search import (
    searchPhotos,
    searchSpots,
    similarByMeaning,
    spotsOnTheWay,
)
from neareast_api.modules.catalog.similarity import similarPhotos
from neareast_api.modules.planning.dto import ProposalRequest, RevisionRequest
from neareast_api.modules.planning.lighting import KST, lightWindows
from neareast_api.modules.planning.preview import previewRoute
from neareast_api.modules.planning.service import createProposal
from neareast_api.modules.plans.dto import TravelConditions

MAX_TRIP_PHOTOS = 30
MAX_PHOTO_RESULTS = 24
MAX_SPOT_RESULTS = 12
MAX_ROUTE_PLACES = 12
MAX_TRIP_DAYS = 7
DESCRIPTION_PREVIEW_LENGTH = 400
DIMENSION_LABELS = {
    "subject": "피사체",
    "mood": "분위기",
    "composition": "구도",
    "time": "시간대",
    "season": "계절",
}
CATEGORY_LABELS = {
    "photo_spot": "사진 스팟",
    "sight": "가볼 곳",
    "food": "식당",
    "cafe": "카페",
    "stay": "숙소",
    "any": "장소",
}
Scope = Literal["at", "walkable", "nearby", "area"]
# Spots are always around something: "at" a single place there is only the place itself.
SpotScope = Literal["walkable", "nearby", "area"]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchPhotosArguments(Arguments):
    near: str | None
    scope: Scope | None
    radiusMeters: int | None
    tagIds: list[str]
    query: str | None
    limit: int | None


class SearchSpotsArguments(Arguments):
    near: str | None
    scope: SpotScope | None
    radiusMeters: int | None
    category: Literal["photo_spot", "sight", "food", "cafe", "stay", "any"]
    tagIds: list[str]
    query: str | None
    limit: int | None


class GetPlaceArguments(Arguments):
    place: str
    date: str | None


class SimilarPhotosArguments(Arguments):
    photoIds: list[str]
    limit: int | None


class UpdateTripArguments(Arguments):
    addPhotoIds: list[str]
    addPlaces: list[str]
    removePhotoIds: list[str]
    clear: bool


class PreviewRouteArguments(Arguments):
    places: list[str] | None
    mode: Literal["walk", "car", "public_transit"]
    optimize: bool


class ProposePlanArguments(Arguments):
    # Null says "the user has not told me": the tool then names what to ask, instead of the
    # model inventing a date or a way to travel.
    startsAt: str | None
    endsAt: str | None
    transportMode: Literal["car", "public_transit", "walk"] | None
    startPlace: str | None
    endPlace: str | None
    walkingLevel: Literal["low", "medium", "high"] | None
    request: str
    # Places the user insisted on ("꼭", "반드시", "빼지 말고"). Everything else collected is a wish.
    mustPlaces: list[str] = []


class RevisePlanArguments(Arguments):
    request: str


@dataclass
class ToolContext:
    session: object
    user: object
    settings: object
    conversation: object
    index: object
    turnId: str
    trip: list
    state: dict
    routeProvider: object = None
    # Turns a search phrase into a meaning vector; None searches by words and tags only.
    embedder: object = None
    # What the user actually wrote: this message, and theirs earlier in the conversation.
    message: str = ""
    userTexts: list = field(default_factory=list)
    cards: list = field(default_factory=list)
    proposals: int = 0


def blank(value):
    return value is None or not str(value).strip()


def resolveLocation(context, near):
    """A named place or area, or the reason the name cannot be used."""
    if blank(near):
        return None, None
    resolution = context.index.gazetteer.resolve(near)
    if resolution.status == "resolved":
        return resolution.location, None
    if resolution.status == "ambiguous":
        return None, {
            "error": "ambiguous_place",
            "query": near,
            "options": [option.name for option in resolution.options],
        }
    return None, {"error": "unknown_place", "query": near}


def resolvePlace(context, text):
    """One stored place by id or by name."""
    if text in context.index.places:
        return context.index.places[text], None
    location, problem = resolveLocation(context, text)
    if problem:
        return None, problem
    if location is None or location.kind != "place":
        return None, {"error": "not_a_single_place", "query": text}
    return context.index.places[location.id], None


def withAreaHint(context, result):
    """For a place without a stored position, names the area it belongs to, if its name says so."""
    if result.get("error") == "location_has_no_coordinates":
        name = result["location"]["name"]
        areas = [
            target.name
            for target in context.index.gazetteer.targets.values()
            if target.kind == "area" and target.name in name
        ]
        if areas:
            result = {**result, "tryNearInstead": areas[0]}
    return result


def tagNames(context, tagIds):
    return [context.index.tags[tagId].name for tagId in tagIds if tagId in context.index.tags]


def photoCardItem(item):
    return {
        "photoId": item["photoId"],
        "title": item["title"],
        "placeId": item["placeId"],
        "placeName": item["placeName"],
        "distanceMeters": item["distanceMeters"],
        "locationPrecision": item["locationPrecision"],
        "imageUrl": f"/api/v1/photos/{item['photoId']}/image",
    }


def searchNotes(result):
    notes = {
        "location": result["location"],
        "radiusMeters": result["radiusMeters"],
        "matched": result["matched"],
    }
    if result["widenedFromMeters"] is not None:
        notes["widenedFromMeters"] = result["widenedFromMeters"]
    return notes


def reach(context, scope, radiusMeters):
    """How far to look, decided by the user's own words whenever they said it.

    The model only signals that the user meant "around" a place; whether that is 800 m or 3 km
    follows the fixed wording rules, so the same sentence always searches the same circle.
    """
    around = scope not in (None, "at") or radiusMeters is not None
    if not around:
        return scope, radiusMeters
    return parseScope(context.message) or scope, parseRadius(context.message) or radiusMeters


def locationAndQuery(context, near, query):
    """The place named in `near`, or failing that a place name written inside the query."""
    location, problem = resolveLocation(context, near)
    query = query or ""
    unconstrained = location is None or location.kind == "city"
    if unconstrained and problem is None and query.strip():
        # "near: 동해시, query: 촛대바위 일출" still means the rock.
        found, rest = context.index.gazetteer.findInText(query)
        if found is not None and found.kind != "city":
            location, query = found, rest
    return location, problem, query.strip()


def embeddingKey(context):
    return (context.settings.embeddingModel, context.settings.embeddingDimensions)


def phraseMeaning(context, query):
    """The search phrase as a vector, when embeddings are available for this catalog."""
    key = embeddingKey(context)
    if not query or context.embedder is None or not context.index.embeddings.get(key):
        return None
    vector = context.embedder(query)
    return {"key": key, "vector": vector} if vector is not None else None


def searchPhotosTool(context, arguments):
    location, problem, query = locationAndQuery(context, arguments.near, arguments.query)
    if problem:
        return problem
    limit = min(max(arguments.limit or 12, 1), MAX_PHOTO_RESULTS)
    scope, radiusMeters = reach(context, arguments.scope, arguments.radiusMeters)
    result = searchPhotos(
        context.index,
        location,
        None if scope == "at" else scope,
        radiusMeters,
        arguments.tagIds,
        query,
        limit,
        semantic=phraseMeaning(context, query),
    )
    if "error" in result:
        return withAreaHint(context, result)
    if result["items"]:
        where = location.name if location else "동해"
        around = result["radiusMeters"] is not None and (location and location.kind == "place")
        context.cards.append(
            {
                "type": "photos",
                "title": f"{where} {'주변 ' if around else ''}사진",
                **searchNotes(result),
                "items": [photoCardItem(item) for item in result["items"]],
            }
        )
    return {
        **searchNotes(result),
        "photos": [
            {
                "photoId": item["photoId"],
                "place": item["placeName"],
                "distanceMeters": item["distanceMeters"],
                "caption": item["caption"],
                "tags": tagNames(context, item["tagIds"]),
            }
            for item in result["items"]
        ],
    }


def searchSpotsTool(context, arguments):
    location, problem, query = locationAndQuery(context, arguments.near, arguments.query)
    if problem:
        return problem
    limit = min(max(arguments.limit or 8, 1), MAX_SPOT_RESULTS)
    scope, radiusMeters = reach(context, arguments.scope, arguments.radiusMeters)
    result = searchSpots(
        context.index,
        location,
        scope,
        radiusMeters,
        arguments.category,
        arguments.tagIds,
        query,
        limit,
    )
    if "error" in result:
        return withAreaHint(context, result)
    walkSeconds = walkingTimes(context, location, result["items"])
    for item in result["items"]:
        item["walkSeconds"] = walkSeconds.get(item["placeId"])
    if result["items"]:
        where = (
            f"{location.name} 주변 "
            if location and location.kind == "place"
            else (f"{location.name} " if location else "동해 ")
        )
        context.cards.append(
            {
                "type": "spots",
                "title": where + CATEGORY_LABELS[arguments.category],
                **searchNotes(result),
                "category": arguments.category,
                "items": [
                    {key: value for key, value in item.items() if key != "score"}
                    for item in result["items"]
                ],
            }
        )
    return {
        **searchNotes(result),
        "category": arguments.category,
        "spots": [
            {
                "placeId": item["placeId"],
                "name": item["name"],
                "category": item["category"],
                "distanceMeters": item["distanceMeters"],
                "walkSeconds": item["walkSeconds"],
                "photoCount": item["photoCount"],
                "tags": tagNames(context, item["tagIds"]),
            }
            for item in result["items"]
        ],
    }


def walkingTimes(context, location, items):
    """Stored TMAP walking times from a named place to each spot. Searching never calls TMAP."""
    if location is None or location.kind != "place" or not location.located:
        return {}
    from neareast_api.modules.planning.routes import TmapRoutes

    routes = context.routeProvider or TmapRoutes(context.session, context.settings)
    origin = {
        "placeId": location.id,
        "name": location.name,
        "latitude": location.latitude,
        "longitude": location.longitude,
    }
    times = {}
    for item in items:
        destination = {
            "placeId": item["placeId"],
            "name": item["name"],
            "latitude": item["latitude"],
            "longitude": item["longitude"],
        }
        stored = routes.cachedRoute(origin, destination, utcNow(), "walk")
        if stored:
            times[item["placeId"]] = stored["durationSeconds"]
    return times


def clock(isoText):
    return datetime.fromisoformat(isoText).astimezone(KST).strftime("%H:%M")


def getPlaceTool(context, arguments):
    place, problem = resolvePlace(context, arguments.place)
    if problem:
        return problem
    travelDate = utcNow().astimezone(KST).date()
    if not blank(arguments.date):
        try:
            travelDate = datetime.fromisoformat(arguments.date).date()
        except ValueError:
            return {"error": "invalid_date", "expected": "YYYY-MM-DD"}
    light = None
    if place.located:
        try:
            windows = lightWindows(place.latitude, place.longitude, travelDate)
            light = {
                "date": windows["date"],
                "sunrise": clock(windows["sunrise"]),
                "sunset": clock(windows["sunset"]),
                "morningGolden": [
                    clock(windows["windows"]["morning_golden"][edge])
                    for edge in ("startsAt", "endsAt")
                ],
                "eveningGolden": [
                    clock(windows["windows"]["evening_golden"][edge])
                    for edge in ("startsAt", "endsAt")
                ],
                "notice": windows["notice"],
            }
        except ValueError:
            light = None
    tags = tagNames(
        context,
        [tagId for tagId, _count in place.photoTags.most_common(5)] or sorted(place.tagIds)[:5],
    )
    detail = {
        "placeId": place.id,
        "name": place.name,
        "category": place.category,
        "description": place.description[:DESCRIPTION_PREVIEW_LENGTH],
        "address": place.address or None,
        "hasCoordinates": place.located,
        "photoCount": len(place.photoIds),
        "tags": tags,
        "light": light,
    }
    context.cards.append(
        {
            "type": "place",
            **detail,
            "latitude": place.latitude,
            "longitude": place.longitude,
            "photoIds": place.photoIds[:6],
        }
    )
    return detail


def similarPhotosTool(context, arguments):
    seeds = [
        photoId for photoId in dict.fromkeys(arguments.photoIds) if photoId in context.index.photos
    ]
    if not seeds:
        return {"error": "unknown_photos", "photoIds": arguments.photoIds[:5]}
    limit = min(max(arguments.limit or 8, 1), MAX_PHOTO_RESULTS)
    matches = similarByMeaning(context.index, seeds, embeddingKey(context), limit)
    if matches is None:
        # No embedding for these photos yet: fall back to shared words and tags.
        matches = [
            {
                "photoId": match["photo"].id,
                "sharedTagIds": match["sharedTagIds"],
                "samePlace": match["samePlace"],
            }
            for match in similarPhotos(
                context.session, seeds, Photo.publicationStatus == "published", limit
            )
        ]
    items = []
    for match in matches:
        photo = context.index.photos.get(match["photoId"])
        if photo is None:
            continue
        items.append(
            {
                "photoId": photo.id,
                "title": photo.title,
                "caption": photo.caption[:90],
                "placeId": photo.placeIds[0] if photo.placeIds else None,
                "placeName": context.index.placeName(photo),
                "distanceMeters": None,
                "locationPrecision": photo.precision,
                "sharedTagIds": match["sharedTagIds"],
                "samePlace": match["samePlace"],
            }
        )
    if items:
        context.cards.append(
            {"type": "photos", "title": "닮은 장면", "items": [photoCardItem(i) for i in items]}
        )
    return {
        "photos": [
            {
                "photoId": item["photoId"],
                "place": item["placeName"],
                "caption": item["caption"],
                "sharedTags": tagNames(context, item["sharedTagIds"]),
                "samePlace": item["samePlace"],
            }
            for item in items
        ]
    }


def tripPlaces(context):
    """Places of the collected photos, in the order they were collected, without repeats."""
    places = {}
    for photoId in context.trip:
        photo = context.index.photos.get(photoId)
        if photo and photo.placeIds:
            places.setdefault(photo.placeIds[0], context.index.places[photo.placeIds[0]])
    return list(places.values())


def tripSummary(context):
    return {
        "photoIds": list(context.trip),
        "places": [{"placeId": place.id, "name": place.name} for place in tripPlaces(context)],
    }


def updateTripTool(context, arguments):
    rejected, added, removed = [], [], []
    if arguments.clear:
        removed, context.trip[:] = list(context.trip), []
    for photoId in arguments.removePhotoIds:
        if photoId in context.trip:
            context.trip.remove(photoId)
            removed.append(photoId)
    wanted = list(arguments.addPhotoIds)
    for name in arguments.addPlaces:
        place, problem = resolvePlace(context, name)
        if problem:
            rejected.append({"place": name, "reason": problem["error"]})
        elif not place.photoIds:
            rejected.append({"place": place.name, "reason": "place_has_no_photo"})
        else:
            # A place is collected through its most saved photo.
            wanted.append(place.photoIds[0])
    for photoId in dict.fromkeys(wanted):
        photo = context.index.photos.get(photoId)
        if photo is None:
            rejected.append({"photoId": photoId, "reason": "unknown_photo"})
        elif photoId in context.trip:
            continue
        elif not photo.placeIds or not context.index.places[photo.placeIds[0]].located:
            # Without a place on the map the photo cannot take part in a route or a plan.
            rejected.append({"photoId": photoId, "reason": "photo_has_no_located_place"})
        elif len(context.trip) >= MAX_TRIP_PHOTOS:
            rejected.append({"photoId": photoId, "reason": "trip_is_full"})
        else:
            context.trip.append(photoId)
            added.append(photoId)
    summary = tripSummary(context)
    context.cards.append({"type": "trip", **summary, "added": added, "removed": removed})
    return {
        "tripPhotoCount": len(context.trip),
        "places": [place["name"] for place in summary["places"]],
        "added": len(added),
        "removed": len(removed),
        "rejected": rejected,
    }


def previewRouteTool(context, arguments):
    if arguments.places:
        places, problems = [], []
        for name in arguments.places[:MAX_ROUTE_PLACES]:
            place, problem = resolvePlace(context, name)
            if problem:
                problems.append(problem)
            else:
                places.append(place)
        if problems:
            return {"error": "unresolved_places", "problems": problems}
    else:
        places = tripPlaces(context)
    unlocated = [place.name for place in places if not place.located]
    if unlocated:
        return {"error": "places_have_no_coordinates", "places": unlocated}
    placeIds = list(dict.fromkeys(place.id for place in places))
    if len(placeIds) < 2:
        return {"error": "need_two_places", "have": [place.name for place in places]}
    result = previewRoute(
        context.session,
        context.settings,
        placeIds,
        arguments.optimize,
        routeProvider=context.routeProvider,
        mode=arguments.mode,
    )
    names = {place.id: place.name for place in places}
    onTheWay = spotsOnTheWay(context.index, result["order"])
    context.cards.append(
        {
            "type": "route",
            **result,
            "onTheWay": onTheWay,
            "places": [
                {
                    "placeId": placeId,
                    "name": names[placeId],
                    "latitude": context.index.places[placeId].latitude,
                    "longitude": context.index.places[placeId].longitude,
                }
                for placeId in result["order"]
            ],
        }
    )
    return {
        "mode": result["mode"],
        "order": [names[placeId] for placeId in result["order"]],
        "optimized": result["optimized"],
        "legs": [
            {
                "from": names[leg["fromPlaceId"]],
                "to": names[leg["toPlaceId"]],
                "mode": leg["mode"],
                # straight_line is a distance as the crow flies, not a route: it has no time.
                "source": leg["source"],
                "distanceMeters": leg["distanceMeters"],
                "durationSeconds": leg["durationSeconds"],
            }
            for leg in result["legs"]
        ],
        "totalDistanceMeters": result["totalDistanceMeters"],
        "totalDurationSeconds": result["totalDurationSeconds"],
        "source": result["source"],
        # Places with photos that lie between two stops anyway. extraMeters is straight-line.
        "onTheWay": [
            {"name": item["name"], "between": item["between"], "photoCount": item["photoCount"]}
            for item in onTheWay
        ],
    }


def localTime(text):
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=KST)


def proposalError(error):
    detail = error.detail
    if isinstance(detail, dict) and detail.get("code") == "planning_in_progress":
        return {"error": "planning_in_progress", "jobId": detail.get("jobId")}
    return {"error": "plan_request_rejected", "detail": str(detail)[:200]}


# A plan is only requested with details the user wrote themselves. The model fills required
# fields with plausible guesses, so each one is checked against the user's own messages.
STATED_DETAILS = [
    (
        "date",
        "여행 날짜",
        r"오늘|내일|모레|글피|이번\s*주|다음\s*주|주말|[월화수목금토일]요일|\d{1,2}\s*월|\d{1,2}\s*일"
        r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}|당일",
    ),
    (
        "time",
        "시작·종료 시각",
        r"\d{1,2}\s*시|\d{1,2}:\d{2}|오전|오후|아침|점심|저녁|새벽|밤|종일|반나절",
    ),
    (
        "transportMode",
        "이동 방법(자차, 대중교통, 도보)",
        r"자차|자동차|차로|차\s*타|차를|차량|렌터카|렌트|운전|드라이브|택시|대중교통|버스|기차|열차"
        r"|KTX|걸어|걷|도보|뚜벅",
    ),
]


RELATIVE_DAYS = {"오늘": 0, "내일": 1, "모레": 2, "글피": 3}
PART_OF_DAY = r"오전|오후|아침|저녁|밤|새벽|낮"
CLOCK_HOUR = (
    rf"(?:{PART_OF_DAY})?\s*(\d{{1,2}})\s*시(?!간)(?:\s*\d{{1,2}}\s*분|\s*반)?|(\d{{1,2}}):\d{{2}}"
)
# Words that set how long the trip lasts without naming a clock time.
TRIP_SPAN = rf"종일|하루|반나절|{PART_OF_DAY}|점심|\d+\s*시간"


def unstatedTimes(said, startsAt, endsAt):
    """Which of the trip's start and end the user never actually gave.

    The model must fill both fields, so a missing one arrives as a plausible invention. Each is
    accepted only when its hour was said, or when the user gave a span such as "오전" or "종일".
    """
    hours = [int(first or second) % 12 for first, second in re.findall(CLOCK_HOUR, said)]
    # "오후 3시" is a clock time; only a part of day standing alone describes a span.
    spanGiven = bool(re.search(TRIP_SPAN, re.sub(CLOCK_HOUR, " ", said)))
    start, end = startsAt.astimezone(KST).hour % 12, endsAt.astimezone(KST).hour % 12
    missing = {}
    if not spanGiven and start not in hours:
        missing["startTime"] = "시작 시각"
    if not spanGiven and (end not in hours or (len(hours) < 2 and end == start)):
        missing["endTime"] = "종료 시각"
    return missing


def statedDateProblem(said, startsAt):
    """The date the user named, when the model's start date is a different one."""
    today = utcNow().astimezone(KST).date()
    given = startsAt.astimezone(KST).date()
    explicit = [
        (int(month), int(day))
        for month, day in re.findall(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", said)
    ]
    if explicit:
        return (
            None
            if (given.month, given.day) in explicit
            else f"{explicit[0][0]}월 {explicit[0][1]}일"
        )
    relative = [word for word in RELATIVE_DAYS if word in said]
    if len(relative) == 1 and given != today + timedelta(days=RELATIVE_DAYS[relative[0]]):
        return relative[0]
    return None


# Words that make a place a must rather than a wish. The same rule as in plan generation.
INSISTING = re.compile(r"꼭|반드시|무조건|필수|빼지\s*말|빼면\s*안")


def proposePlanTool(context, arguments):
    said = " ".join(context.userTexts or [context.message])
    questions = {
        name: question
        for name, question, pattern in STATED_DETAILS
        if not re.search(pattern, said, flags=re.IGNORECASE)
    }
    if blank(arguments.startsAt) or blank(arguments.endsAt):
        questions.setdefault("time", STATED_DETAILS[1][1])
    if blank(arguments.transportMode):
        questions.setdefault("transportMode", STATED_DETAILS[2][1])
    if questions:
        return {
            "error": "missing_trip_details",
            "missing": list(questions),
            "askUserFor": list(questions.values()),
            "note": "사용자가 직접 말하지 않은 값이다. 추측해서 다시 호출하지 말고 사용자에게 묻는다.",
        }
    try:
        startsAt, endsAt = localTime(arguments.startsAt), localTime(arguments.endsAt)
    except ValueError:
        return {"error": "invalid_datetime", "expected": "2026-11-22T10:00:00+09:00"}
    if endsAt <= startsAt:
        return {"error": "end_before_start"}
    if endsAt <= utcNow():
        return {"error": "trip_already_ended", "now": utcNow().astimezone(KST).isoformat()}
    if endsAt - startsAt > timedelta(days=MAX_TRIP_DAYS):
        return {"error": "trip_exceeds_seven_days"}
    questions = unstatedTimes(said, startsAt, endsAt)
    if questions:
        return {
            "error": "missing_trip_details",
            "missing": list(questions),
            "askUserFor": list(questions.values()),
            "note": "사용자가 직접 말하지 않은 값이다. 추측해서 다시 호출하지 말고 사용자에게 묻는다.",
        }
    wrongDate = statedDateProblem(said, startsAt)
    if wrongDate:
        return {
            "error": "trip_date_mismatch",
            "userSaid": wrongDate,
            "note": "startsAt의 날짜가 사용자가 말한 날짜와 다르다. state.now 기준으로 다시 계산해 호출한다.",
        }
    endpoints = {}
    for fieldName, name in (
        ("startPlaceId", arguments.startPlace),
        ("endPlaceId", arguments.endPlace),
    ):
        if blank(name):
            continue
        place, problem = resolvePlace(context, name)
        if problem:
            return problem
        if not place.located:
            return {"error": "places_have_no_coordinates", "places": [place.name]}
        endpoints[fieldName] = place.id
    # Collected places are wishes: the plan fits in what it realistically can and says what it
    # left out. Only places the user insisted on, in their own words, must be in it.
    wished = [place.id for place in tripPlaces(context) if place.located]
    required = []
    if INSISTING.search(said):
        for name in arguments.mustPlaces:
            place, problem = resolvePlace(context, name)
            if place is not None and not problem and place.located and place.id not in required:
                required.append(place.id)
    conditions = TravelConditions(
        startsAt=startsAt,
        endsAt=endsAt,
        transportMode=arguments.transportMode,
        walkingLevel=arguments.walkingLevel,
        selectedPhotoIds=list(context.trip),
        requiredPlaceIds=required,
        **endpoints,
    )
    return queueProposal(context, conditions, wished, required, arguments.request)


def queueProposal(context, conditions, wished, required, request):
    """Hands a plan request to the planner and shows the card that follows its progress."""
    context.proposals += 1
    payload = ProposalRequest(
        clientRequestId=f"agent-{context.turnId}-{context.proposals}"[:64],
        conditions=conditions,
        instruction=request[:4000],
        conversationId=context.conversation.id,
        wishedPlaceIds=[placeId for placeId in wished if placeId not in required],
    )
    try:
        job = createProposal(context.session, context.user, payload)
    except HTTPException as error:
        return proposalError(error)
    context.state["proposalJobId"] = job.id
    context.cards.append({"type": "plan_proposal", "jobId": job.id, "status": job.status})
    return {
        "jobId": job.id,
        "status": job.status,
        "requiredPlaces": [context.index.places[placeId].name for placeId in required],
        "wishedPlaces": [context.index.places[placeId].name for placeId in wished],
        "note": "일정은 백그라운드에서 만들어지며 완성되면 화면에 표시된다. 결과를 지어내지 않는다. "
        "담아 둔 곳은 거리와 시간이 맞는 만큼만 들어가고, 빠진 곳은 일정과 함께 안내된다.",
    }


def latestPlan(context):
    return context.session.scalar(
        select(TravelPlan)
        .where(
            TravelPlan.userId == context.user.id,
            TravelPlan.conversationId == context.conversation.id,
        )
        .order_by(TravelPlan.updatedAt.desc())
        .limit(1)
    )


# How the user says they will get around, for a plan asked for again in other words.
TRANSPORT_WORDS = (
    ("public_transit", r"대중교통|버스|기차|열차|KTX"),
    ("car", r"자차|자동차|차로|차\s*타|차를|차량|렌터카|렌트|운전|드라이브|택시"),
    ("walk", r"걸어|걷|도보|뚜벅"),
)


def planAgain(context, request):
    """A new plan with the dates of the last one asked for, when there is no saved plan to revise.

    "먼 곳은 빼줘" or "대중교통으로 다시 짜줘" after a proposal that was not confirmed, or that
    could not be made, means: the same trip, planned again. The dates and hours are the ones
    the user already gave; the way to travel changes only if they name another.
    """
    last = context.session.get(AiJob, context.state.get("proposalJobId") or "")
    previous = (last.input.get("conditions") or {}) if last and last.kind == "travel_plan" else {}
    if not (previous.get("startsAt") and previous.get("endsAt") and previous.get("transportMode")):
        return {
            "error": "no_plan_to_revise",
            "note": "저장된 일정도, 앞서 요청한 일정도 없다. 날짜·시간·이동 방법을 물은 뒤 propose_plan을 호출한다.",
        }
    startsAt, endsAt = localTime(previous["startsAt"]), localTime(previous["endsAt"])
    if endsAt <= utcNow():
        return {"error": "trip_already_ended", "now": utcNow().astimezone(KST).isoformat()}
    mode = next(
        (name for name, pattern in TRANSPORT_WORDS if re.search(pattern, request)),
        previous["transportMode"],
    )
    wished = [place.id for place in tripPlaces(context) if place.located]
    conditions = TravelConditions(
        startsAt=startsAt,
        endsAt=endsAt,
        transportMode=mode,
        walkingLevel=previous.get("walkingLevel"),
        selectedPhotoIds=list(context.trip),
        requiredPlaceIds=[],
        startPlaceId=previous.get("startPlaceId"),
        endPlaceId=previous.get("endPlaceId"),
    )
    return queueProposal(context, conditions, wished, [], request)


def revisePlanTool(context, arguments):
    plan = latestPlan(context)
    if plan is None:
        # Nothing is saved yet: the request is about the plan still being worked out.
        return planAgain(context, arguments.request)
    context.proposals += 1
    payload = RevisionRequest(
        clientRequestId=f"agent-{context.turnId}-{context.proposals}"[:64],
        expectedRevision=plan.revision,
        instruction=arguments.request[:4000],
    )
    try:
        job = createProposal(context.session, context.user, payload, basePlan=plan)
    except HTTPException as error:
        return proposalError(error)
    context.state["proposalJobId"] = job.id
    context.cards.append(
        {"type": "plan_proposal", "jobId": job.id, "status": job.status, "basePlanId": plan.id}
    )
    return {
        "jobId": job.id,
        "status": job.status,
        "basePlan": plan.title,
        "note": "수정안은 백그라운드에서 만들어지며 사용자가 확정해야 저장된다.",
    }


TOOLS = {
    "search_photos": (
        SearchPhotosArguments,
        searchPhotosTool,
        "공개 사진을 찾는다. 사용자가 사진·장면·풍경을 보여 달라고 할 때 쓴다. "
        "near는 장소나 권역 이름만(예: 묵호역, 추암), scope는 그 주변을 얼마나 볼지, "
        "tagIds는 아래 태그 id, query는 태그로 표현되지 않는 장면 묘사(예: 역 간판, 노을 지는 골목).",
    ),
    "search_spots": (
        SearchSpotsArguments,
        searchSpotsTool,
        "가볼 곳을 찾는다. 사진 스팟·명소·맛집·카페·숙소 추천이나 '주변에 뭐 있어'에 쓴다. "
        "scope: '바로 앞·걸어서'는 walkable, '주변·근처'는 nearby, '~쪽·일대'는 area. "
        "category: photo_spot(사진이 있는 곳, 기본), sight, food, cafe, stay, any.",
    ),
    "get_place": (
        GetPlaceArguments,
        getPlaceTool,
        "한 장소의 설명·사진 수·일출/일몰과 빛 좋은 시간대를 본다. date는 YYYY-MM-DD, 없으면 오늘.",
    ),
    "similar_photos": (
        SimilarPhotosArguments,
        similarPhotosTool,
        "주어진 사진과 장면이 닮은 사진을 찾는다. '이런 느낌 더 보여줘'에 쓴다.",
    ),
    "update_trip": (
        UpdateTripArguments,
        updateTripTool,
        "여행에 담은 사진 목록을 바꾼다. 사용자가 장소 이름으로 담아 달라고 하면(예: '묵호등대도 담아줘') "
        "사진을 먼저 찾지 말고 바로 addPlaces에 그 이름을 넣는다(대표 사진이 담긴다). "
        "addPhotoIds는 직전 결과의 photoId, removePhotoIds는 뺄 사진, clear는 전부 비우기.",
    ),
    "preview_route": (
        PreviewRouteArguments,
        previewRouteTool,
        "장소들을 순서대로 이동할 때의 구간별 거리·시간을 본다. places가 null이면 담은 장소를 쓴다. "
        "optimize는 사용자가 순서 추천을 원할 때만 true.",
    ),
    "propose_plan": (
        ProposePlanArguments,
        proposePlanTool,
        "담은 장소를 포함한 출사 일정을 만든다. startsAt/endsAt은 +09:00 ISO 시각. "
        "사용자가 말하지 않은 날짜·시각·이동 방법은 추측하지 말고 null로 둔다(도구가 물어볼 것을 알려 준다). "
        "request에는 사용자의 나머지 요청을 한국어로 적는다(예: '빼도 된다', '알아서', '여유 있게'도 그대로). "
        "mustPlaces에는 사용자가 '꼭', '반드시', '빼지 말고'라고 못 박은 장소 이름만 넣고, 그런 말이 없으면 비운다.",
    ),
    "revise_plan": (
        RevisePlanArguments,
        revisePlanTool,
        "일정을 고친다. 확정해 저장한 일정(state.plan)이 있으면 그 수정안을 만들고, 없으면 앞서 요청한 날짜·시간으로 "
        "일정을 다시 짠다('먼 곳은 빼줘', '대중교통으로 다시 짜줘', '더 여유 있게'). request에 사용자의 말을 그대로 적는다.",
    ),
}


def toolSchemas(index):
    """Tool definitions for the model, with the tag vocabulary of this catalog."""
    grouped = {}
    for tag in sorted(index.tags.values(), key=lambda tag: tag.id):
        grouped.setdefault(tag.dimension, []).append(f"{tag.id}({tag.name})")
    vocabulary = " 태그: " + "; ".join(
        f"{DIMENSION_LABELS.get(dimension, dimension)} " + ", ".join(tags)
        for dimension, tags in sorted(grouped.items())
    )
    return [
        {
            "name": name,
            "description": description + (vocabulary if "tagIds" in model.model_fields else ""),
            "parameters": strictSchema(model),
        }
        for name, (model, _handler, description) in TOOLS.items()
    ]


def runTool(context, name, arguments):
    """Runs one tool call. Whatever goes wrong comes back as data the model can act on."""
    if name not in TOOLS:
        return {"error": "unknown_tool", "name": name}
    model, handler, _description = TOOLS[name]
    try:
        parsed = model.model_validate(arguments)
    except ValidationError as error:
        fields = sorted({".".join(str(part) for part in item["loc"]) for item in error.errors()})
        return {"error": "invalid_arguments", "fields": fields[:8]}
    try:
        return handler(context, parsed)
    except AiFailure as failure:
        return {"error": failure.code}
