import math
import re

from sqlalchemy import select

from neareast_api.db.entities import (
    Photo,
    PhotoPlace,
    PhotoTag,
    Place,
    PlaceSave,
    PlaceSource,
    PlaceTag,
    Source,
)
from neareast_api.modules.catalog.service import photoResponses, visiblePhotoFilter
from neareast_api.modules.preferences.service import getPreferences


def distanceMeters(origin, destination):
    lat1, lat2 = math.radians(origin["latitude"]), math.radians(destination["latitude"])
    difference = math.radians(destination["longitude"] - origin["longitude"])
    value = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(difference / 2) ** 2
    )
    return 6371000 * 2 * math.asin(min(1, math.sqrt(value)))


def candidateCatalog(session, user, conditions, includeSavedPlaces):
    preferences = getPreferences(session, user.id)
    explicit = {
        item["tagId"]: item["weight"] for item in preferences if item["origin"] == "explicit"
    }
    onboarding = {
        item["tagId"]: item["weight"] for item in preferences if item["origin"] == "onboarding"
    }
    effective = {**onboarding, **explicit}
    preferredTags = conditions.preferredTagIds or [
        identifier for identifier, weight in effective.items() if weight > 0
    ]
    savedIds = (
        set(session.scalars(select(PlaceSave.placeId).where(PlaceSave.userId == user.id)))
        if includeSavedPlaces
        else set()
    )
    placeTags = {}
    for placeId, tagId in session.execute(select(PlaceTag.placeId, PlaceTag.tagId)):
        placeTags.setdefault(placeId, set()).add(tagId)
    photos = session.scalars(select(Photo).where(visiblePhotoFilter(user))).all()
    photoMap = {photo.id: photo for photo in photos}
    photoTags = {}
    for photoId, tagId in session.execute(
        select(PhotoTag.photoId, PhotoTag.tagId).where(PhotoTag.photoId.in_(photoMap))
    ):
        photoTags.setdefault(photoId, set()).add(tagId)
    placePhotos = {}
    for relation in session.scalars(select(PhotoPlace).where(PhotoPlace.photoId.in_(photoMap))):
        placePhotos.setdefault(relation.placeId, []).append(relation.photoId)
        placeTags.setdefault(relation.placeId, set()).update(photoTags.get(relation.photoId, set()))
    sources = {}
    for relation, source in session.execute(
        select(PlaceSource, Source).join(Source, Source.id == PlaceSource.sourceId)
    ):
        if source.url:
            sources.setdefault(relation.placeId, []).append(
                {"sourceId": source.id, "title": source.title, "url": source.url}
            )
    candidates = []
    for place in session.scalars(select(Place)):
        if (
            place.latitude is None
            or place.longitude is None
            or place.accessStatus in {"closed", "restricted"}
            or place.kind == "heritage"
        ):
            continue
        # The MVP is geographically bounded to Donghae; ambiguous distant records remain in the catalog.
        if not (37.3 <= place.latitude <= 37.7 and 128.8 <= place.longitude <= 129.3):
            continue
        tags = placeTags.get(place.id, set())
        required = place.id in conditions.requiredPlaceIds
        if tags & set(conditions.excludedTagIds) and not required:
            continue
        relatedIds = list(dict.fromkeys(placePhotos.get(place.id, [])))
        selectedIds = [
            identifier for identifier in relatedIds if identifier in conditions.selectedPhotoIds
        ]
        relatedIds.sort(
            key=lambda identifier: (
                identifier not in selectedIds,
                -len(photoTags.get(identifier, set()) & set(preferredTags)),
                identifier,
            )
        )
        nearPhotos = []
        for photo in photos:
            if photo.id in relatedIds or photo.cameraLatitude is None:
                continue
            distance = distanceMeters(
                {"latitude": place.latitude, "longitude": place.longitude},
                {"latitude": photo.cameraLatitude, "longitude": photo.cameraLongitude},
            )
            if distance <= 500:
                nearPhotos.append(
                    {
                        "photoId": photo.id,
                        "distanceMeters": round(distance),
                        "locationStatus": photo.locationStatus,
                    }
                )
        score = (
            len(tags & set(preferredTags)) * 3
            + (3 if place.id in savedIds else 0)
            + (5 if selectedIds else 0)
        )
        candidates.append(
            {
                "placeId": place.id,
                "name": place.name,
                "kind": place.kind,
                "latitude": place.latitude,
                "longitude": place.longitude,
                "coordinateStatus": place.coordinateStatus,
                "address": place.address,
                "accessStatus": place.accessStatus,
                "description": (place.description or "")[:600],
                "tagIds": sorted(tags),
                "saved": place.id in savedIds,
                "required": required,
                "score": score,
                "photoIds": relatedIds[:12],
                "photoContext": [
                    {
                        "photoId": identifier,
                        "title": photoMap[identifier].title,
                        "tagIds": sorted(photoTags.get(identifier, set())),
                        "lightCondition": photoMap[identifier].cameraMetadata.get("lightCondition"),
                        "lightConditionOrigin": photoMap[identifier].cameraMetadata.get(
                            "lightConditionOrigin"
                        ),
                        "capturedAt": (
                            photoMap[identifier].capturedAt.isoformat()
                            if photoMap[identifier].capturedAt
                            else None
                        ),
                        "capturedDate": photoMap[identifier].capturedDate,
                        "capturedTime": photoMap[identifier].capturedTime,
                        "capturedTimezone": photoMap[identifier].capturedTimezone,
                        "estimatedTimeOfDay": (
                            {
                                "value": photoMap[identifier].aiMetadata.get("timeOfDay"),
                                "confidence": photoMap[identifier].aiMetadata.get("timeConfidence"),
                                "origin": "ai_estimated",
                                "evidence": photoMap[identifier].aiMetadata.get("timeEvidence"),
                            }
                            if photoMap[identifier].aiMetadata.get("reviewStatus") != "rejected"
                            else None
                        ),
                    }
                    for identifier in relatedIds[:3]
                ],
                "nearbyPhotos": sorted(nearPhotos, key=lambda item: item["distanceMeters"])[:12],
                "sources": sources.get(place.id, [])[:5],
            }
        )
    candidates.sort(
        key=lambda item: (
            not item["required"],
            -item["score"],
            not item["photoIds"],
            item["placeId"],
        )
    )
    selected = candidates[:45]
    preservedIds = {
        "station_donghae",
        "station_mukho",
        conditions.startPlaceId,
        conditions.endPlaceId,
        *conditions.requiredPlaceIds,
    }
    for candidate in candidates:
        if candidate["placeId"] in preservedIds and candidate not in selected:
            selected.append(candidate)
    return selected, preferredTags, preferences


def galleryForPlace(session, user, candidate):
    related = candidate["photoIds"]
    nearbyIds = [item["photoId"] for item in candidate["nearbyPhotos"]]
    identifiers = list(dict.fromkeys(related + nearbyIds))
    photos = session.scalars(
        select(Photo).where(Photo.id.in_(identifiers), visiblePhotoFilter(user))
    ).all()
    photoMap = {photo.id: photo for photo in photos}
    serialized = photoResponses(
        session,
        [photoMap[identifier] for identifier in identifiers if identifier in photoMap],
        user,
    )
    distances = {item["photoId"]: item for item in candidate["nearbyPhotos"]}
    for photo in serialized:
        photo["relationToStop"] = "same_subject" if photo["id"] in related else "nearby_camera"
        photo["nearbyEvidence"] = distances.get(photo["id"])
    return serialized


# A restaurant counts as near a stop when it is a short walk away, in a straight line.
RESTAURANT_RADIUS_METERS = 700
RESTAURANT_SUGGESTIONS = 3


def restaurantPlaces(session):
    """Restaurants of the catalog that have coordinates, read once per plan."""
    # Imported here: the agent package builds on planning, not the other way round.
    from neareast_api.modules.agent.search import CATEGORY_RULES, categorize

    foodNames = dict(CATEGORY_RULES)["food"]
    restaurants = []
    for place in session.scalars(select(Place).where(Place.latitude.is_not(None))):
        if place.accessStatus in {"closed", "restricted"}:
            continue
        if categorize(place.name, place.description, place.kind) != "food":
            continue
        # A beach or village whose description merely mentions eateries is not a restaurant:
        # the name has to say so, or the record has to come from the restaurant list.
        if not (re.search(foodNames, place.name) or place.id.startswith("planner_")):
            continue
        restaurants.append(
            {
                "placeId": place.id,
                "name": place.name,
                "latitude": place.latitude,
                "longitude": place.longitude,
            }
        )
    return restaurants


def restaurantsNear(restaurants, origin, excludedIds=()):
    """Up to three restaurants within a short walk of a point, nearest first."""
    near = sorted(
        (
            (distanceMeters(origin, restaurant), restaurant)
            for restaurant in restaurants
            if restaurant["placeId"] not in excludedIds
        ),
        key=lambda pair: pair[0],
    )
    return [
        {
            "placeId": restaurant["placeId"],
            "name": restaurant["name"],
            # Straight-line distance, said as such: no route was asked for.
            "straightMeters": int(round(meters, -1)),
        }
        for meters, restaurant in near
        if meters <= RESTAURANT_RADIUS_METERS
    ][:RESTAURANT_SUGGESTIONS]
