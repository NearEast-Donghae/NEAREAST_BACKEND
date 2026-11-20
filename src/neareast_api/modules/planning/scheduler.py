from datetime import datetime, time, timedelta
from itertools import permutations

from neareast_api.core.llm import AiFailure
from neareast_api.modules.planning.lighting import KST, lightWindows
from neareast_api.modules.planning.repository import distanceMeters


def proxyDistance(order, origin, destination):
    sequence = [origin, *[item[1] for item in order], destination]
    return sum(
        distanceMeters(first, second) for first, second in zip(sequence, sequence[1:], strict=False)
    )


# People walk a few minutes rather than wait for a bus; a car trip stays a car trip.
SHORT_WALK_METERS = 700
# The planner's own order is kept unless it wanders this much further than the shortest one.
ORIGINAL_ORDER_TOLERANCE = 1.25
# Longest single walk accepted, by how much walking the traveller wants.
WALKING_LIMIT_MINUTES = {"low": 20, "medium": 40, "high": 60}
# On a trip made entirely on foot each leg may be longer.
WALKING_TRIP_LIMIT_MINUTES = {"low": 30, "medium": 60, "high": 90}
# Faster than anyone walks a town: a leg needing more than this is too far without asking the provider.
BRISK_METERS_PER_SECOND = 1.6


def walkingLimitSeconds(transportMode, walkingLevel):
    limits = WALKING_TRIP_LIMIT_MINUTES if transportMode == "walk" else WALKING_LIMIT_MINUTES
    return limits[walkingLevel or "medium"] * 60


def routeForLeg(routes, origin, destination, departureAt, transportMode, walkingLimit):
    """The leg's route and the mode actually used.

    A drive is always a drive and a walk a walk; only a transit trip mixes in walking, for hops
    too short for a bus, the way transit directions themselves do.
    """
    straight = distanceMeters(origin, destination)
    if transportMode == "walk":
        if straight / BRISK_METERS_PER_SECOND > walkingLimit:
            raise AiFailure("walking_limit_exceeded")
        return routes.findRoute(origin, destination, departureAt, "walk"), "walk"
    if transportMode == "public_transit" and straight <= SHORT_WALK_METERS:
        try:
            walk = routes.findRoute(origin, destination, departureAt, "walk")
            if walk["walkingSeconds"] <= walkingLimit:
                return walk, "walk"
        except AiFailure:
            # Transit still gets its chance; its own failure is the one reported.
            pass
    return routes.findRoute(origin, destination, departureAt, transportMode), transportMode


def candidateOrders(spots, origin, destination):
    """Up to three visit orders, best guess first, ranked by straight-line distance alone.

    Ranking costs no provider call; routes are fetched only for an order that is actually tried.
    """

    def proxy(order):
        return proxyDistance(order, origin, destination)

    ranked = sorted(permutations(spots), key=proxy)
    original = tuple(spots)
    alternatives = [order for order in ranked if order != original][:2]
    # The model's order follows the light; it gives way only when it clearly zigzags.
    if not alternatives or proxy(original) <= proxy(ranked[0]) * ORIGINAL_ORDER_TOLERANCE:
        return [original, *alternatives]
    return [alternatives[0], original, *alternatives[1:]]


def scheduleDay(spots, origin, destination, startsAt, endsAt, transportMode, walkingLevel, routes):
    options = candidateOrders(spots, origin, destination)
    feasible, failures, tried = [], [], 0
    for order in options:
        tried += 1
        clock, previous, stops, legs = startsAt, origin, [], []
        travelSeconds, walkSeconds = 0, 0
        walkingLimit = walkingLimitSeconds(transportMode, walkingLevel)
        try:
            for intent, candidate in order:
                route, legMode = routeForLeg(
                    routes, previous, candidate, clock, transportMode, walkingLimit
                )
                legArrival = clock + timedelta(seconds=route["durationSeconds"])
                if route["walkingSeconds"] > walkingLimit:
                    raise AiFailure("walking_limit_exceeded")
                bufferMinutes = 5 if legMode == "walk" else 10 if legMode == "public_transit" else 15
                arrival = legArrival + timedelta(minutes=bufferMinutes)
                lighting = lightWindows(
                    candidate["latitude"], candidate["longitude"], startsAt.date()
                )
                selectedWindow = lighting["windows"].get(intent.lightBand)
                if selectedWindow:
                    windowStart = datetime.fromisoformat(selectedWindow["startsAt"])
                    windowEnd = datetime.fromisoformat(selectedWindow["endsAt"])
                    arrival = max(arrival, windowStart)
                    minimumOverlap = min(10, intent.stayMinutes)
                    if arrival + timedelta(minutes=minimumOverlap) > windowEnd:
                        raise AiFailure("light_window_missed")
                departure = arrival + timedelta(minutes=intent.stayMinutes)
                if departure > endsAt:
                    raise AiFailure("trip_end_exceeded")
                legs.append(
                    {
                        **route,
                        "originId": previous["placeId"],
                        "destinationId": candidate["placeId"],
                        "departureAt": clock.isoformat(),
                        "arrivalAt": legArrival.isoformat(),
                        "bufferMinutes": bufferMinutes,
                        "mode": legMode,
                    }
                )
                stops.append(
                    {
                        "placeId": candidate["placeId"],
                        "name": candidate["name"],
                        "arrivalAt": arrival.isoformat(),
                        "departureAt": departure.isoformat(),
                        "dayIndex": intent.dayIndex,
                        "isRequired": candidate["required"],
                        "reason": intent.reason,
                        "lighting": lighting,
                        "selectedLightBand": intent.lightBand,
                        "sources": candidate["sources"],
                        "coordinateStatus": candidate["coordinateStatus"],
                        "accessStatus": candidate["accessStatus"],
                    }
                )
                travelSeconds += route["durationSeconds"]
                walkSeconds += route["walkingSeconds"]
                clock, previous = departure, candidate
            lastRoute, lastMode = routeForLeg(
                routes, previous, destination, clock, transportMode, walkingLimit
            )
            if lastRoute["walkingSeconds"] > walkingLimit:
                raise AiFailure("walking_limit_exceeded")
            lastArrival = clock + timedelta(seconds=lastRoute["durationSeconds"], minutes=10)
            if lastArrival > endsAt:
                raise AiFailure("return_after_trip_end")
            legs.append(
                {
                    **lastRoute,
                    "originId": previous["placeId"],
                    "destinationId": destination["placeId"],
                    "departureAt": clock.isoformat(),
                    "arrivalAt": (
                        clock + timedelta(seconds=lastRoute["durationSeconds"])
                    ).isoformat(),
                    "bufferMinutes": 10,
                    "mode": lastMode,
                }
            )
            feasible.append(
                {
                    "stops": stops,
                    "legs": legs,
                    "travelSeconds": travelSeconds + lastRoute["durationSeconds"],
                    "walkingSeconds": walkSeconds + lastRoute["walkingSeconds"],
                    "endArrivalAt": lastArrival.isoformat(),
                }
            )
            # The first order that fits the day is used; further orders would only spend calls.
            break
        except AiFailure as error:
            if error.code in {
                "route_call_budget_exhausted",
                "transit_key_missing",
                "tmap_key_missing",
                "tmap_http_401",
                "tmap_http_403",
                "tmap_http_429",
            }:
                raise
            failures.append(error.code)
    if not feasible:
        return {
            "feasible": False,
            "reasons": sorted(set(failures)),
            "alternativesChecked": tried,
        }
    best = min(feasible, key=lambda result: (result["travelSeconds"], result["walkingSeconds"]))
    return {
        **best,
        "feasible": True,
        "alternativesChecked": tried,
        "optimizationScope": "LLM-selected stops; visit orders ranked by straight-line distance, routed one at a time until one fits",
    }


def buildSchedule(intent, candidateMap, routes):
    conditions = intent.conditions
    startsAt, endsAt = conditions.startsAt.astimezone(KST), conditions.endsAt.astimezone(KST)
    origin, destination = candidateMap[conditions.startPlaceId], candidateMap[conditions.endPlaceId]
    dayCount = (endsAt.date() - startsAt.date()).days + 1
    days = []
    for dayIndex in range(dayCount):
        travelDate = startsAt.date() + timedelta(days=dayIndex)
        dayStart = startsAt if dayIndex == 0 else datetime.combine(travelDate, time(9), KST)
        dayEnd = endsAt if dayIndex == dayCount - 1 else datetime.combine(travelDate, time(18), KST)
        selected = [
            (spot, candidateMap[spot.placeId]) for spot in intent.spots if spot.dayIndex == dayIndex
        ]
        if not selected:
            days.append(
                {
                    "dayIndex": dayIndex,
                    "date": travelDate.isoformat(),
                    "feasible": True,
                    "stops": [],
                    "legs": [],
                    "travelSeconds": 0,
                    "walkingSeconds": 0,
                    "notice": "자유 일정",
                }
            )
            continue
        result = scheduleDay(
            selected,
            origin,
            destination,
            dayStart,
            dayEnd,
            conditions.transportMode,
            conditions.walkingLevel,
            routes,
        )
        days.append({"dayIndex": dayIndex, "date": travelDate.isoformat(), **result})
    return {
        "feasible": all(day["feasible"] for day in days),
        "days": days,
        "totalTravelSeconds": sum(day.get("travelSeconds", 0) for day in days),
        "totalWalkingSeconds": sum(day.get("walkingSeconds", 0) for day in days),
        "routeApiCalls": routes.calls,
    }
