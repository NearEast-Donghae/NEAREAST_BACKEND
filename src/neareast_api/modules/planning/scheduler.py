from datetime import datetime, time, timedelta
from itertools import permutations

from neareast_api.core.llm import AiFailure
from neareast_api.modules.planning.lighting import KST, lightWindows
from neareast_api.modules.planning.repository import distanceMeters
from neareast_api.modules.planning.routes import DETOUR_FACTOR, ESTIMATE_SPEEDS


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


# Light that exists at one time of day only: a stop asking for it fixes its place in the day.
TIMED_LIGHT_BANDS = {"sunrise", "morning_golden", "evening_golden", "blue_hour", "night"}
# Meal breaks by rule: the hour is kept free, where to eat is left to the traveller.
MEALS = [
    ("lunch", "점심 식사", time(11, 30), time(13, 30)),
    ("dinner", "저녁 식사", time(17, 30), time(19, 30)),
]
MEAL_MINUTES = 60
# Someone who sets out at noon has eaten: no break is planned this soon after the start.
MIN_MINUTES_BEFORE_MEAL = 90
MEAL_NOTE = "식사 시간으로 비워 두었어요. 식당은 정하지 않았으니 근처에서 자유롭게 드세요."
# Failures of the route provider itself; another visit order would fail the same way.
PROVIDER_FAILURES = {
    "route_call_budget_exhausted",
    "transit_key_missing",
    "tmap_key_missing",
    "tmap_http_401",
    "tmap_http_403",
    "tmap_http_429",
}


def candidateOrders(spots, origin, destination):
    """Up to three visit orders, most natural first, ranked by straight-line distance alone.

    Ranking costs no provider call; routes are fetched only for an order that is actually tried.
    """

    def proxy(order):
        return proxyDistance(order, origin, destination)

    ranked = sorted(permutations(spots), key=proxy)
    original = tuple(spots)
    alternatives = [order for order in ranked if order != original][:2]
    # With no stop tied to a time of day, nothing justifies passing a place and coming back:
    # the shortest way through is the natural one. With such a stop the model's order, which
    # follows the light, stands unless it clearly zigzags.
    timed = any(intent.lightBand in TIMED_LIGHT_BANDS for intent, _candidate in spots)
    tolerance = ORIGINAL_ORDER_TOLERANCE if timed else 1.0
    if not alternatives or proxy(original) <= proxy(ranked[0]) * tolerance + 1:
        return [original, *alternatives]
    return [alternatives[0], original, *alternatives[1:]]


def mealDue(clock, dayStart, taken):
    """The meal whose hour has come at this moment between two places, or None."""
    if clock - dayStart < timedelta(minutes=MIN_MINUTES_BEFORE_MEAL):
        return None
    local = clock.astimezone(KST).time()
    for name, label, opens, closes in MEALS:
        if name not in taken and opens <= local <= closes:
            return name, label
    return None


def scheduleOrder(
    order,
    origin,
    destination,
    startsAt,
    endsAt,
    transportMode,
    walkingLimit,
    routes,
    breaks,
    keepLight=True,
    stayScale=1.0,
):
    """Times for one visit order, or AiFailure naming why it does not fit the day.

    `breaks` collects the meal breaks as they are placed, so the caller knows whether a failed
    attempt contained one; None plans the day without breaks. With `keepLight` off a stop is
    visited when the traveller gets there, whatever the light; `stayScale` shortens the stays.
    """
    withMeals = breaks is not None
    breaks = breaks if withMeals else []
    clock, previous, stops, legs = startsAt, origin, [], []
    travelSeconds, walkSeconds, taken = 0, 0, set()

    def pauseForMeal():
        # A meal is taken where the traveller already is, before moving on.
        nonlocal clock
        meal = mealDue(clock, startsAt, taken) if withMeals else None
        if meal:
            name, label = meal
            taken.add(name)
            ends = clock + timedelta(minutes=MEAL_MINUTES)
            breaks.append(
                {
                    "kind": "meal",
                    "meal": name,
                    "label": label,
                    "startsAt": clock.isoformat(),
                    "endsAt": ends.isoformat(),
                    "afterPlaceId": previous["placeId"],
                    "note": MEAL_NOTE,
                }
            )
            clock = ends

    for intent, candidate in order:
        pauseForMeal()
        route, legMode = routeForLeg(
            routes, previous, candidate, clock, transportMode, walkingLimit
        )
        legArrival = clock + timedelta(seconds=route["durationSeconds"])
        if route["walkingSeconds"] > walkingLimit:
            raise AiFailure("walking_limit_exceeded")
        bufferMinutes = 5 if legMode == "walk" else 10 if legMode == "public_transit" else 15
        arrival = legArrival + timedelta(minutes=bufferMinutes)
        lighting = lightWindows(candidate["latitude"], candidate["longitude"], startsAt.date())
        selectedWindow = lighting["windows"].get(intent.lightBand) if keepLight else None
        stayMinutes = max(MINIMUM_STAY_MINUTES, round(intent.stayMinutes * stayScale))
        stayMinutes = min(stayMinutes, intent.stayMinutes)
        if selectedWindow:
            windowStart = datetime.fromisoformat(selectedWindow["startsAt"])
            windowEnd = datetime.fromisoformat(selectedWindow["endsAt"])
            arrival = max(arrival, windowStart)
            minimumOverlap = min(10, intent.stayMinutes)
            if arrival + timedelta(minutes=minimumOverlap) > windowEnd:
                raise AiFailure("light_window_missed")
        departure = arrival + timedelta(minutes=stayMinutes)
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
    pauseForMeal()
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
            "arrivalAt": (clock + timedelta(seconds=lastRoute["durationSeconds"])).isoformat(),
            "bufferMinutes": 10,
            "mode": lastMode,
        }
    )
    return {
        "stops": stops,
        "legs": legs,
        "breaks": breaks,
        "travelSeconds": travelSeconds + lastRoute["durationSeconds"],
        "walkingSeconds": walkSeconds + lastRoute["walkingSeconds"],
        "endArrivalAt": lastArrival.isoformat(),
    }


# How a day that does not fit as asked is loosened, mildest first. The traveller asked for a
# plan: the light and the length of a stay are wishes, the hours of the trip are not.
RELAXATIONS = (
    ("light", {"keepLight": False}),
    ("light_and_stay", {"keepLight": False, "stayScale": 0.5}),
)
MINIMUM_STAY_MINUTES = 15
# Loosening helps a day that ran out of time or missed its light. It cannot shorten a walk.
TIME_FAILURES = {"light_window_missed", "trip_end_exceeded", "return_after_trip_end"}


def scheduleDay(spots, origin, destination, startsAt, endsAt, transportMode, walkingLevel, routes):
    options = candidateOrders(spots, origin, destination)
    walkingLimit = walkingLimitSeconds(transportMode, walkingLevel)
    fitted, failures, tried = None, [], 0
    for order in options:
        tried += 1
        for breaks in ([], None):
            try:
                fitted = scheduleOrder(
                    order,
                    origin,
                    destination,
                    startsAt,
                    endsAt,
                    transportMode,
                    walkingLimit,
                    routes,
                    breaks,
                )
            except AiFailure as error:
                if error.code in PROVIDER_FAILURES:
                    raise
                failures.append(error.code)
                if breaks:
                    # The day was too full with a meal break in it: once more without one.
                    continue
                break
            fitted["mealBreaksOmitted"] = breaks is None
            break
        # The first order that fits the day is used; further orders would only spend calls.
        if fitted:
            break
    relaxed = None
    if not fitted and options and TIME_FAILURES & set(failures):
        # Loosened plans are tried on the shortest order only: each try may spend route calls.
        for relaxed, loosening in RELAXATIONS:
            try:
                fitted = scheduleOrder(
                    options[0],
                    origin,
                    destination,
                    startsAt,
                    endsAt,
                    transportMode,
                    walkingLimit,
                    routes,
                    None,
                    **loosening,
                )
            except AiFailure as error:
                if error.code in PROVIDER_FAILURES:
                    raise
                failures.append(error.code)
                continue
            fitted["mealBreaksOmitted"] = True
            fitted["relaxed"] = relaxed
            break
    if not fitted:
        return {
            "feasible": False,
            "reasons": sorted(set(failures)),
            "alternativesChecked": tried,
        }
    return {
        **fitted,
        "feasible": True,
        "alternativesChecked": tried,
        "optimizationScope": "LLM-selected stops; visit orders ranked by straight-line distance, routed one at a time until one fits",
    }


# Trimming a day works on guesses, before any route is asked for: each hop by straight line, each
# stay at three quarters of what was asked (a full day may still shorten its stays a little).
TRIM_STAY_SHARE = 0.75
TRIM_LEG_BUFFER_SECONDS = 600
# After a day still fails with real routes, this many more stops may be given up, one at a time.
TRIM_RETRIES = 2


def trimCost(spots, origin, destination, transportMode):
    """Guessed seconds for a day: nearest stop first from the origin, then back to the end."""
    remaining, here, seconds = list(spots), origin, 0.0
    speed = ESTIMATE_SPEEDS[transportMode]
    while remaining:
        nearest = min(remaining, key=lambda spot: distanceMeters(here, spot[1]))
        remaining.remove(nearest)
        seconds += distanceMeters(here, nearest[1]) * DETOUR_FACTOR / speed
        seconds += TRIM_LEG_BUFFER_SECONDS + nearest[0].stayMinutes * 60 * TRIM_STAY_SHARE
        here = nearest[1]
    return seconds + distanceMeters(here, destination) * DETOUR_FACTOR / speed


def dearestOptional(spots, origin, destination, transportMode):
    """The stop nobody insisted on whose removal saves the most of the day, or None."""
    optional = [spot for spot in spots if not spot[1].get("required")]
    if not optional:
        return None
    return min(
        optional,
        key=lambda spot: trimCost(
            [other for other in spots if other is not spot], origin, destination, transportMode
        ),
    )


def trimToFit(spots, origin, destination, startsAt, endsAt, transportMode, walkingLimit):
    """The stops a day can realistically hold, and the ones set aside.

    The traveller collected these places as wishes. Stops they did not insist on are given up,
    costliest first, until the day fits; on foot, a stop too far to walk to goes first.
    """
    kept, setAside = list(spots), []
    if transportMode == "walk":
        reach = walkingLimit * BRISK_METERS_PER_SECOND
        for spot in list(kept):
            others = [origin, destination] + [other[1] for other in kept if other is not spot]
            tooFar = min(distanceMeters(spot[1], other) for other in others) > reach
            if tooFar and not spot[1].get("required"):
                kept.remove(spot)
                setAside.append(spot)
                # Why it was given up decides what the traveller is told: another way to travel
                # would bring this one back, more hours would not.
                spot[1]["leftOutReason"] = "too_far_to_walk"
    available = (endsAt - startsAt).total_seconds()
    while trimCost(kept, origin, destination, transportMode) > available:
        dearest = dearestOptional(kept, origin, destination, transportMode)
        if dearest is None:
            break
        kept.remove(dearest)
        setAside.append(dearest)
    return kept, setAside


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
        walkingLimit = walkingLimitSeconds(conditions.transportMode, conditions.walkingLevel)
        selected, setAside = trimToFit(
            selected, origin, destination, dayStart, dayEnd, conditions.transportMode, walkingLimit
        )
        result = {
            "feasible": True,
            "stops": [],
            "legs": [],
            "travelSeconds": 0,
            "walkingSeconds": 0,
        }
        for _retry in range(TRIM_RETRIES + 1):
            if not selected:
                break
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
            dearest = dearestOptional(selected, origin, destination, conditions.transportMode)
            if result["feasible"] or dearest is None:
                break
            # Real routes were slower than the guess: one more wish is given up and the day retried.
            selected.remove(dearest)
            setAside.append(dearest)
            if conditions.transportMode == "walk" and "walking_limit_exceeded" in result["reasons"]:
                dearest[1]["leftOutReason"] = "too_far_to_walk"
        days.append(
            {
                "dayIndex": dayIndex,
                "date": travelDate.isoformat(),
                **result,
                "leftOut": [
                    {
                        "placeId": candidate["placeId"],
                        "name": candidate["name"],
                        "reason": candidate.get("leftOutReason", "no_time"),
                    }
                    for _spot, candidate in setAside
                ],
            }
        )
    return {
        "feasible": all(day["feasible"] for day in days),
        "days": days,
        "totalTravelSeconds": sum(day.get("travelSeconds", 0) for day in days),
        "totalWalkingSeconds": sum(day.get("walkingSeconds", 0) for day in days),
        "routeApiCalls": routes.calls,
    }
