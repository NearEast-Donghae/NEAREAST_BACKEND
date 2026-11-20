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


def scheduleDay(spots, origin, destination, startsAt, endsAt, transportMode, walkingLevel, routes):
    rankedOrders = sorted(
        permutations(spots), key=lambda order: proxyDistance(order, origin, destination)
    )
    originalOrder = tuple(spots)
    # Preserve the model's light-aware order alongside geographically short alternatives.
    options = [originalOrder, *[order for order in rankedOrders if order != originalOrder][:2]]
    feasible, failures = [], []
    for order in options:
        clock, previous, stops, legs = startsAt, origin, [], []
        travelSeconds, walkSeconds = 0, 0
        try:
            for intent, candidate in order:
                route = routes.findRoute(previous, candidate, clock, transportMode)
                legArrival = clock + timedelta(seconds=route["durationSeconds"])
                walkingLimit = {"low": 20, "medium": 40, "high": 60}[walkingLevel or "medium"] * 60
                if route["walkingSeconds"] > walkingLimit:
                    raise AiFailure("walking_limit_exceeded")
                bufferMinutes = 10 if transportMode == "public_transit" else 15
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
                        "mode": transportMode,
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
            lastRoute = routes.findRoute(previous, destination, clock, transportMode)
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
                    "mode": transportMode,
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
            "alternativesChecked": len(options),
        }
    best = min(feasible, key=lambda result: (result["travelSeconds"], result["walkingSeconds"]))
    return {
        **best,
        "feasible": True,
        "alternativesChecked": len(options),
        "optimizationScope": "LLM-selected stops; up to 3 geographic order candidates compared using provider travel times",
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
