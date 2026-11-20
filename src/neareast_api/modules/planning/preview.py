from itertools import permutations

from fastapi import HTTPException
from sqlalchemy import select

from neareast_api.core.llm import AiFailure
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Place
from neareast_api.modules.planning.repository import distanceMeters
from neareast_api.modules.planning.routes import TmapRoutes
from neareast_api.modules.planning.scheduler import (
    SHORT_WALK_METERS,
    WALKING_LIMIT_MINUTES,
    routeForLeg,
)

# Beyond this straight-line distance a leg is shown as a drive, not walked.
WALK_MAX_METERS = 2000
# Every order is compared up to this many places; beyond it a greedy order is improved by swaps.
EXACT_ORDER_LIMIT = 8
# Ordering only: rough costs for pairs without a provider answer. Never returned to clients.
ESTIMATED_WALK_DETOUR = 1.3
WALK_METERS_PER_SECOND = 1.2
ESTIMATED_DRIVE_DETOUR = 1.4
# (metres per second, fixed seconds for parking or waiting)
ESTIMATED_RIDES = {"car": (8.3, 300), "public_transit": (5.5, 600)}
TRAVEL_HINTS = {"walk": "walk", "car": "drive", "public_transit": "transit"}
PREVIEW_WALKING_LIMIT_SECONDS = WALKING_LIMIT_MINUTES["medium"] * 60


def loadStops(session, placeIds):
    places = {
        place.id: place for place in session.scalars(select(Place).where(Place.id.in_(placeIds)))
    }
    missing = [placeId for placeId in placeIds if placeId not in places]
    if missing:
        raise HTTPException(404, "Place not found")
    withoutCoordinates = [
        placeId
        for placeId in placeIds
        if places[placeId].latitude is None or places[placeId].longitude is None
    ]
    if withoutCoordinates:
        raise HTTPException(
            422, {"code": "place_has_no_coordinates", "placeIds": withoutCoordinates}
        )
    return [
        {
            "placeId": placeId,
            "name": places[placeId].name,
            "latitude": places[placeId].latitude,
            "longitude": places[placeId].longitude,
        }
        for placeId in placeIds
    ]


def straightLeg(origin, destination, mode, travelHint, reason=None):
    return {
        "fromPlaceId": origin["placeId"],
        "toPlaceId": destination["placeId"],
        "mode": mode,
        "source": "straight_line",
        "travelHint": travelHint,
        "distanceMeters": round(distanceMeters(origin, destination)),
        # A straight line is not a route, so no travel time is claimed for it.
        "durationSeconds": None,
        "walkingSeconds": None,
        "path": [
            [origin["longitude"], origin["latitude"]],
            [destination["longitude"], destination["latitude"]],
        ],
        "segments": [],
        "fallbackReason": reason,
    }


def tripLeg(routes, origin, destination, departureAt, mode):
    if mode == "walk" and distanceMeters(origin, destination) > WALK_MAX_METERS:
        return straightLeg(origin, destination, "walk", "drive")
    try:
        if mode == "walk":
            route, usedMode = routes.findRoute(origin, destination, departureAt, "walk"), "walk"
        else:
            # Close places are walked even on a car or transit trip, as in the planner.
            route, usedMode = routeForLeg(
                routes, origin, destination, departureAt, mode, PREVIEW_WALKING_LIMIT_SECONDS
            )
    except AiFailure as error:
        return straightLeg(origin, destination, mode, TRAVEL_HINTS[mode], error.code)
    geometry = route.get("geometry") or {}
    return {
        "fromPlaceId": origin["placeId"],
        "toPlaceId": destination["placeId"],
        "mode": usedMode,
        "source": "tmap",
        "travelHint": TRAVEL_HINTS[usedMode],
        "distanceMeters": route["distanceMeters"],
        "durationSeconds": route["durationSeconds"],
        "walkingSeconds": route.get("walkingSeconds"),
        "path": [point for line in geometry.get("coordinates", []) for point in line],
        # Transit only: the walk, bus and train parts in order.
        "segments": route.get("segments", []),
        "fallbackReason": None,
    }


def storedDuration(routes, origin, destination, departureAt, mode):
    # Travel time is close to symmetric: an answer stored in either direction is enough to rank.
    for first, second in ((origin, destination), (destination, origin)):
        cached = routes.cachedRoute(first, second, departureAt, mode)
        if cached:
            return cached["durationSeconds"]
    return None


def orderingCost(routes, origin, destination, departureAt, mode):
    straight = distanceMeters(origin, destination)
    walked = straight <= (WALK_MAX_METERS if mode == "walk" else SHORT_WALK_METERS)
    if walked:
        stored = storedDuration(routes, origin, destination, departureAt, "walk")
        if stored is not None:
            return stored
        try:
            return routes.findRoute(origin, destination, departureAt, "walk")["durationSeconds"]
        except AiFailure:
            return straight * ESTIMATED_WALK_DETOUR / WALK_METERS_PER_SECOND
    if mode != "walk":
        # Car and transit quotas are small, so ranking never spends a call on them.
        stored = storedDuration(routes, origin, destination, departureAt, mode)
        if stored is not None:
            return stored
    speed, overhead = ESTIMATED_RIDES["public_transit" if mode == "public_transit" else "car"]
    return straight * ESTIMATED_DRIVE_DETOUR / speed + overhead


def pathCost(order, costs):
    return sum(costs[first][second] for first, second in zip(order, order[1:], strict=False))


def bestOrder(count, costs):
    """Visit order starting at index 0 with the smallest total cost; the trip does not return."""
    rest = range(1, count)
    if count <= EXACT_ORDER_LIMIT:
        return list(
            min(((0, *order) for order in permutations(rest)), key=lambda o: pathCost(o, costs))
        )
    order, remaining = [0], set(rest)
    while remaining:
        nearest = min(remaining, key=lambda index: (costs[order[-1]][index], index))
        order.append(nearest)
        remaining.remove(nearest)
    improved = True
    while improved:
        improved = False
        for start in range(1, count - 1):
            for end in range(start + 1, count):
                candidate = order[:start] + order[start : end + 1][::-1] + order[end + 1 :]
                if pathCost(candidate, costs) < pathCost(order, costs) - 1e-9:
                    order, improved = candidate, True
    return order


def previewRoute(
    session, settings, placeIds, optimize=False, routeProvider=None, mode="walk", departureAt=None
):
    stops = loadStops(session, list(dict.fromkeys(placeIds)))
    routes = routeProvider or TmapRoutes(session, settings)
    departureAt = departureAt or utcNow()
    optimized = False
    if optimize and len(stops) > 2:
        costs = [[0.0] * len(stops) for _ in stops]
        for first in range(len(stops)):
            for second in range(first + 1, len(stops)):
                cost = orderingCost(routes, stops[first], stops[second], departureAt, mode)
                costs[first][second] = costs[second][first] = cost
        order = bestOrder(len(stops), costs)
        optimized = order != list(range(len(stops)))
        stops = [stops[index] for index in order]
    legs = [
        tripLeg(routes, origin, destination, departureAt, mode)
        for origin, destination in zip(stops, stops[1:], strict=False)
    ]
    sources = {leg["source"] for leg in legs}
    allRouted = sources == {"tmap"}
    return {
        "mode": mode,
        "order": [stop["placeId"] for stop in stops],
        "optimized": optimized,
        "legs": legs,
        "totalDistanceMeters": sum(leg["distanceMeters"] for leg in legs),
        # A total that silently skipped straight-line legs would understate the trip.
        "totalDurationSeconds": sum(leg["durationSeconds"] for leg in legs) if allRouted else None,
        "totalWalkingSeconds": sum(leg["walkingSeconds"] or 0 for leg in legs)
        if allRouted
        else None,
        "source": "tmap"
        if allRouted
        else "straight_line"
        if sources == {"straight_line"}
        else "mixed",
        "routeApiCalls": routes.calls,
    }


# A walking route several times longer than the straight line usually means a misplaced coordinate.
SUSPICIOUS_DETOUR_RATIO = 3


def warmWalkingRoutes(session, settings, dryRun=False, limit=None, pause=lambda: None):
    """Fetch and store the walking route for every pair of photographed places within walking range."""
    from neareast_api.db.entities import Photo, PhotoPlace

    photographed = set(
        session.scalars(
            select(PhotoPlace.placeId)
            .join(Photo, Photo.id == PhotoPlace.photoId)
            .where(Photo.publicationStatus == "published")
        )
    )
    places = [
        {
            "placeId": place.id,
            "name": place.name,
            "latitude": place.latitude,
            "longitude": place.longitude,
        }
        for place in session.scalars(select(Place).order_by(Place.id))
        if place.latitude is not None
        and place.longitude is not None
        and (place.id in photographed or place.kind == "station")
    ]
    pairs = [
        (origin, destination)
        for origin in places
        for destination in places
        if origin["placeId"] != destination["placeId"]
        and distanceMeters(origin, destination) <= WALK_MAX_METERS
    ]
    routes = TmapRoutes(session, settings.model_copy(update={"maxRouteCalls": limit or len(pairs)}))
    now = utcNow()
    report = {
        "dryRun": dryRun,
        "places": len(places),
        "pairs": len(pairs),
        "alreadyStored": 0,
        "fetched": 0,
        "failed": {},
        "suspicious": [],
    }
    for origin, destination in pairs:
        route = routes.cachedRoute(origin, destination, now, "walk")
        if route:
            report["alreadyStored"] += 1
        elif dryRun:
            continue
        else:
            try:
                route = routes.findRoute(origin, destination, now, "walk")
                report["fetched"] += route.get("cached") is False
                pause()
            except AiFailure as error:
                report["failed"][error.code] = report["failed"].get(error.code, 0) + 1
                if error.code in {
                    "tmap_key_missing",
                    "tmap_http_401",
                    "tmap_http_403",
                    "tmap_http_429",
                    "route_call_budget_exhausted",
                }:
                    # Nothing further can succeed in this run.
                    break
                continue
        straight = distanceMeters(origin, destination)
        if straight >= 50 and route["distanceMeters"] / straight > SUSPICIOUS_DETOUR_RATIO:
            report["suspicious"].append(
                {
                    "from": origin["name"],
                    "to": destination["name"],
                    "straightMeters": round(straight),
                    "walkMeters": route["distanceMeters"],
                }
            )
    report["remaining"] = report["pairs"] - report["alreadyStored"] - report["fetched"]
    session.flush()
    return report
